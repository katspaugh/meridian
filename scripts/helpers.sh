#!/bin/sh
# Fetch the pinned bd, build the pinned dtach and build meridian-host, meridian and meridian-ts for one architecture.
# Usage: scripts/helpers.sh ARCH OUTDIR    (ARCH is arm64 or x86_64)
# Writes OUTDIR/{bd,dtach,meridian-host,meridian,meridian-ts,meridian-graph}, their licenses and dtach-0.9.tar.gz.
# Downloads and builds are cached in build/helpers/ARCH/ and checked again on every run.
# meridian-host and meridian need Rust (core/rust-toolchain.toml names the version); scripts/zig.sh fetches the Zig that meridian-host needs.
set -eu

BEADS_VERSION=1.3.4
BEADS_URL=https://github.com/steveyegge/beads/releases/download/v$BEADS_VERSION
BEADS_ARM64_SHA256=b08a9c15bff80c42235f32946f94a6566a7d90944fe8afe45f3fd2f350596cdb
BEADS_AMD64_SHA256=05e713a2da8eeaba40b924184735d9a34d2da8669e4d3ac50cc716605ba10640
DTACH_VERSION=0.9
DTACH_URL=https://downloads.sourceforge.net/project/dtach/dtach/$DTACH_VERSION/dtach-$DTACH_VERSION.tar.gz
DTACH_SHA256=32e9fd6923c553c443fab4ec9c1f95d83fa47b771e6e1dafb018c567291492f3

TS_VERSION=0.27.3
TS_URL=https://github.com/tree-sitter/tree-sitter/archive/refs/tags/v$TS_VERSION.tar.gz
TS_SHA256=4aa0c32f52ea3088a26e96caded6c663ff8f10069a0e11011f15f320c0e0e0d7

TS_SWIFT_VERSION=0.7.3
TS_SWIFT_URL=https://github.com/alex-pinkus/tree-sitter-swift/releases/download/$TS_SWIFT_VERSION/tree-sitter-swift.tar.gz
TS_SWIFT_SHA256=c595b41459b0816f246ec27f60e08392ff453135e12ef47a1852ed37fe6705fe

TS_PYTHON_VERSION=0.25.0
TS_PYTHON_URL=https://github.com/tree-sitter/tree-sitter-python/archive/refs/tags/v$TS_PYTHON_VERSION.tar.gz
TS_PYTHON_SHA256=4609a3665a620e117acf795ff01b9e965880f81745f287a16336f4ca86cf270c

TS_TYPESCRIPT_VERSION=0.23.2
TS_TYPESCRIPT_URL=https://github.com/tree-sitter/tree-sitter-typescript/archive/refs/tags/v$TS_TYPESCRIPT_VERSION.tar.gz
TS_TYPESCRIPT_SHA256=2c4ce711ae8d1218a3b2f899189298159d672870b5b34dff5d937bed2f3e8983

TS_JAVASCRIPT_VERSION=0.25.0
TS_JAVASCRIPT_URL=https://github.com/tree-sitter/tree-sitter-javascript/archive/refs/tags/v$TS_JAVASCRIPT_VERSION.tar.gz
TS_JAVASCRIPT_SHA256=9712fc283d3dc01d996d20b6392143445d05867a7aad76fdd723824468428b86

TS_GO_VERSION=0.25.0
TS_GO_URL=https://github.com/tree-sitter/tree-sitter-go/archive/refs/tags/v$TS_GO_VERSION.tar.gz
TS_GO_SHA256=2dc241b97872c53195e01b86542b411a3c1a6201d9c946c78d5c60c063bba1ef

TS_RUST_VERSION=0.24.2
TS_RUST_URL=https://github.com/tree-sitter/tree-sitter-rust/archive/refs/tags/v$TS_RUST_VERSION.tar.gz
TS_RUST_SHA256=061e90a539a55a6aa65dceb0ad6425c50ab1a6e3e6d4ba430e2795ed4550f10e

fail() { echo "helpers.sh: $*" >&2; exit 1; }

[ $# -eq 2 ] || fail "usage: scripts/helpers.sh arm64|x86_64 OUTDIR"
arch=$1
out=$2
case $arch in
    arm64) beads_arch=arm64 beads_sha256=$BEADS_ARM64_SHA256 rust_target=aarch64-apple-darwin ;;
    x86_64) beads_arch=amd64 beads_sha256=$BEADS_AMD64_SHA256 rust_target=x86_64-apple-darwin ;;
    *) fail "unsupported architecture: $arch" ;;
esac
beads_tarball=beads_${BEADS_VERSION}_darwin_$beads_arch.tar.gz
dtach_tarball=dtach-$DTACH_VERSION.tar.gz

root=$(cd "$(dirname "$0")/.." && pwd)
cache=$root/build/helpers/$arch
mkdir -p "$cache" "$out"

# verify FILE SHA256: a mismatch removes the file, so the next run downloads it again.
verify() {
    if ! (cd "$(dirname "$1")" && echo "$2  $(basename "$1")" | shasum -a 256 -c -s); then
        rm -f "$1"
        fail "checksum mismatch for $(basename "$1")"
    fi
}

# fetch URL FILE SHA256
fetch() {
    if [ ! -f "$2" ]; then
        curl -fsSL --retry 3 -o "$2.part" "$1"
        mv "$2.part" "$2"
    fi
    verify "$2" "$3"
}

# Beads: the upstream checksums.txt must list the same hash that is pinned here.
if [ ! -f "$cache/checksums.txt" ]; then
    curl -fsSL --retry 3 -o "$cache/checksums.txt.part" "$BEADS_URL/checksums.txt"
    mv "$cache/checksums.txt.part" "$cache/checksums.txt"
fi
grep -qx "$beads_sha256  $beads_tarball" "$cache/checksums.txt" \
    || fail "$beads_tarball is not listed with the pinned checksum in Beads checksums.txt"
fetch "$BEADS_URL/$beads_tarball" "$cache/$beads_tarball" "$beads_sha256"
fetch "$DTACH_URL" "$cache/$dtach_tarball" "$DTACH_SHA256"

fetch "$TS_URL" "$cache/tree-sitter-$TS_VERSION.tar.gz" "$TS_SHA256"
fetch "$TS_SWIFT_URL" "$cache/tree-sitter-swift-$TS_SWIFT_VERSION.tar.gz" "$TS_SWIFT_SHA256"
fetch "$TS_PYTHON_URL" "$cache/tree-sitter-python-$TS_PYTHON_VERSION.tar.gz" "$TS_PYTHON_SHA256"
fetch "$TS_TYPESCRIPT_URL" "$cache/tree-sitter-typescript-$TS_TYPESCRIPT_VERSION.tar.gz" "$TS_TYPESCRIPT_SHA256"
fetch "$TS_JAVASCRIPT_URL" "$cache/tree-sitter-javascript-$TS_JAVASCRIPT_VERSION.tar.gz" "$TS_JAVASCRIPT_SHA256"
fetch "$TS_GO_URL" "$cache/tree-sitter-go-$TS_GO_VERSION.tar.gz" "$TS_GO_SHA256"
fetch "$TS_RUST_URL" "$cache/tree-sitter-rust-$TS_RUST_VERSION.tar.gz" "$TS_RUST_SHA256"

if [ ! -x "$cache/bd" ] || [ ! -f "$cache/beads-LICENSE" ] || [ "$cache/$beads_tarball" -nt "$cache/bd" ]; then
    work=$(mktemp -d)
    tar -xzf "$cache/$beads_tarball" -C "$work"
    bd=$(find "$work" -type f -name bd | head -n 1)
    license=$(find "$work" -type f -name LICENSE | head -n 1)
    [ -n "$bd" ] && [ -n "$license" ] || fail "$beads_tarball has no bd or LICENSE"
    cp "$license" "$cache/beads-LICENSE"
    cp "$bd" "$cache/bd"
    chmod 755 "$cache/bd"
    rm -rf "$work"
fi

if [ ! -x "$cache/dtach" ] || [ ! -f "$cache/dtach-COPYING" ] || [ "$cache/$dtach_tarball" -nt "$cache/dtach" ]; then
    work=$(mktemp -d)
    tar -xzf "$cache/$dtach_tarball" -C "$work"
    flags="-arch $arch -mmacosx-version-min=26.0"
    (
        cd "$work/dtach-$DTACH_VERSION"
        ./configure CFLAGS="-O2 $flags" LDFLAGS="$flags" --host="$arch-apple-darwin" >/dev/null
        make >/dev/null
    )
    cp "$work/dtach-$DTACH_VERSION/COPYING" "$cache/dtach-COPYING"
    cp "$work/dtach-$DTACH_VERSION/dtach" "$cache/dtach"
    rm -rf "$work"
fi

# meridian-host and meridian, the core: rebuilt when anything in core/ or a pin changes.
host_hash=$(cd "$root" && {
    find core -type f ! -path 'core/target/*' | LC_ALL=C sort | while IFS= read -r f; do shasum -a 256 "$f"; done
    shasum -a 256 scripts/zig.sh scripts/host_licenses.py
} | shasum -a 256 | cut -d' ' -f1)
if [ ! -x "$cache/meridian-host" ] || [ ! -x "$cache/meridian" ] || [ ! -f "$cache/meridian-host-LICENSES" ] \
    || [ "$(cat "$cache/meridian-host.hash" 2>/dev/null)" != "$host_hash" ]; then
    if ! command -v cargo >/dev/null 2>&1; then
        [ -x "$HOME/.cargo/bin/cargo" ] || fail "cargo was found neither in PATH nor in ~/.cargo/bin. Meridian needs Rust: install it from https://rustup.rs"
        PATH=$HOME/.cargo/bin:$PATH
    fi
    zig=$("$root/scripts/zig.sh")
    rm -f "$cache/meridian-host.hash"
    echo "helpers.sh: building meridian-host and meridian for $arch (the first build takes a few minutes)" >&2
    (cd "$root/core" && ZIG=$zig MACOSX_DEPLOYMENT_TARGET=26.0 \
        cargo build --release --locked --target "$rust_target" \
        -p meridian-host --bin meridian-host -p meridian-cli --bin meridian)
    cp "$root/core/target/$rust_target/release/meridian-host" "$root/core/target/$rust_target/release/meridian" "$cache/"
    (cd "$root/core" && python3 "$root/scripts/host_licenses.py" "$root/core" "$rust_target" "$zig" "$cache/meridian-host-LICENSES")
    echo "$host_hash" > "$cache/meridian-host.hash"
fi

# meridian-ts: rebuilt when its source, a pinned version or the way it is built changes.
ts_hash=$(cd "$root" && cat scripts/meridian_ts.c scripts/helpers.sh | shasum -a 256 | cut -d' ' -f1)
if [ ! -x "$cache/meridian-ts" ] || [ ! -f "$cache/treesitter-LICENSE" ] \
    || [ "$(cat "$cache/meridian-ts.hash" 2>/dev/null)" != "$ts_hash" ]; then
    rm -f "$cache/meridian-ts.hash"
    work=$(mktemp -d)
    mkdir -p "$work/swift" "$work/obj"
    tar -xzf "$cache/tree-sitter-$TS_VERSION.tar.gz" -C "$work"
    tar -xzf "$cache/tree-sitter-swift-$TS_SWIFT_VERSION.tar.gz" -C "$work/swift"
    tar -xzf "$cache/tree-sitter-python-$TS_PYTHON_VERSION.tar.gz" -C "$work"
    tar -xzf "$cache/tree-sitter-typescript-$TS_TYPESCRIPT_VERSION.tar.gz" -C "$work"
    tar -xzf "$cache/tree-sitter-javascript-$TS_JAVASCRIPT_VERSION.tar.gz" -C "$work"
    tar -xzf "$cache/tree-sitter-go-$TS_GO_VERSION.tar.gz" -C "$work"
    tar -xzf "$cache/tree-sitter-rust-$TS_RUST_VERSION.tar.gz" -C "$work"

    ts_root="$work/tree-sitter-$TS_VERSION"
    cflags="-O2 -std=c11 -arch $arch -mmacosx-version-min=26.0 -I$ts_root/lib/include"
    clang $cflags -I"$ts_root/lib/src" -c "$ts_root/lib/src/lib.c" -o "$work/obj/ts.o"
    clang $cflags -I"$work/swift/src" -c "$work/swift/src/parser.c" -o "$work/obj/swift_p.o"
    clang $cflags -I"$work/swift/src" -c "$work/swift/src/scanner.c" -o "$work/obj/swift_s.o"
    clang $cflags -I"$work/tree-sitter-python-$TS_PYTHON_VERSION/src" -c "$work/tree-sitter-python-$TS_PYTHON_VERSION/src/parser.c" -o "$work/obj/python_p.o"
    clang $cflags -I"$work/tree-sitter-python-$TS_PYTHON_VERSION/src" -c "$work/tree-sitter-python-$TS_PYTHON_VERSION/src/scanner.c" -o "$work/obj/python_s.o"
    ts_ts_root="$work/tree-sitter-typescript-$TS_TYPESCRIPT_VERSION"
    clang $cflags -I"$ts_ts_root/typescript/src" -I"$ts_ts_root/common" -c "$ts_ts_root/typescript/src/parser.c" -o "$work/obj/ts_p.o"
    clang $cflags -I"$ts_ts_root/typescript/src" -I"$ts_ts_root/common" -c "$ts_ts_root/typescript/src/scanner.c" -o "$work/obj/ts_s.o"
    clang $cflags -I"$ts_ts_root/tsx/src" -I"$ts_ts_root/common" -c "$ts_ts_root/tsx/src/parser.c" -o "$work/obj/tsx_p.o"
    clang $cflags -I"$ts_ts_root/tsx/src" -I"$ts_ts_root/common" -c "$ts_ts_root/tsx/src/scanner.c" -o "$work/obj/tsx_s.o"
    clang $cflags -I"$work/tree-sitter-javascript-$TS_JAVASCRIPT_VERSION/src" -c "$work/tree-sitter-javascript-$TS_JAVASCRIPT_VERSION/src/parser.c" -o "$work/obj/js_p.o"
    clang $cflags -I"$work/tree-sitter-javascript-$TS_JAVASCRIPT_VERSION/src" -c "$work/tree-sitter-javascript-$TS_JAVASCRIPT_VERSION/src/scanner.c" -o "$work/obj/js_s.o"
    clang $cflags -I"$work/tree-sitter-go-$TS_GO_VERSION/src" -c "$work/tree-sitter-go-$TS_GO_VERSION/src/parser.c" -o "$work/obj/go_p.o"
    clang $cflags -I"$work/tree-sitter-rust-$TS_RUST_VERSION/src" -c "$work/tree-sitter-rust-$TS_RUST_VERSION/src/parser.c" -o "$work/obj/rust_p.o"
    clang $cflags -I"$work/tree-sitter-rust-$TS_RUST_VERSION/src" -c "$work/tree-sitter-rust-$TS_RUST_VERSION/src/scanner.c" -o "$work/obj/rust_s.o"
    clang $cflags -Wall -Wextra "-DMERIDIAN_TS_BUILD=\"$ts_hash\"" -c "$root/scripts/meridian_ts.c" -o "$work/obj/main.o"
    clang -O2 -arch "$arch" -mmacosx-version-min=26.0 "$work"/obj/*.o -o "$cache/meridian-ts"
    chmod 755 "$cache/meridian-ts"

    {
        printf '=== tree-sitter %s (MIT) ===\n' "$TS_VERSION"
        cat "$ts_root/LICENSE"
        printf '\n=== tree-sitter-swift %s (MIT) ===\n' "$TS_SWIFT_VERSION"
        cat "$work/swift/LICENSE"
        printf '\n=== tree-sitter-python %s (MIT) ===\n' "$TS_PYTHON_VERSION"
        cat "$work/tree-sitter-python-$TS_PYTHON_VERSION/LICENSE"
        printf '\n=== tree-sitter-typescript %s (MIT) ===\n' "$TS_TYPESCRIPT_VERSION"
        cat "$ts_ts_root/LICENSE"
        printf '\n=== tree-sitter-javascript %s (MIT) ===\n' "$TS_JAVASCRIPT_VERSION"
        cat "$work/tree-sitter-javascript-$TS_JAVASCRIPT_VERSION/LICENSE"
        printf '\n=== tree-sitter-go %s (MIT) ===\n' "$TS_GO_VERSION"
        cat "$work/tree-sitter-go-$TS_GO_VERSION/LICENSE"
        printf '\n=== tree-sitter-rust %s (MIT) ===\n' "$TS_RUST_VERSION"
        cat "$work/tree-sitter-rust-$TS_RUST_VERSION/LICENSE"
    } > "$cache/treesitter-LICENSE"
    rm -rf "$work"
    echo "$ts_hash" > "$cache/meridian-ts.hash"
fi

for tool in bd dtach meridian-host meridian meridian-ts; do
    archs=$(lipo -archs "$cache/$tool")
    [ "$archs" = "$arch" ] || fail "$tool is built for '$archs', not $arch"
done

non_sys=$(otool -L "$cache/meridian-ts" | tail -n +2 | awk '{print $1}' | grep -v '^/usr/lib/libSystem\.B\.dylib$' || true)
[ -z "$non_sys" ] || fail "meridian-ts links non-system libraries: $non_sys"

cp "$root/scripts/meridian-graph" "$cache/meridian-graph"
chmod 755 "$cache/meridian-graph"

cp "$cache/bd" "$cache/dtach" "$cache/meridian-host" "$cache/meridian" "$cache/meridian-ts" "$cache/meridian-graph" "$cache/beads-LICENSE" "$cache/dtach-COPYING" \
    "$cache/meridian-host-LICENSES" "$cache/treesitter-LICENSE" "$cache/$dtach_tarball" "$out/"
