#!/bin/sh
# Fetch the pinned Zig for this Mac into the build cache, check its SHA-256 and print the path of its zig binary.
# Usage: ZIG=$(scripts/zig.sh)
# Zig only runs at build time, to build libghostty-vt for meridian-host. It cross-compiles, so the host's Zig
# builds both architectures.
set -eu

ZIG_VERSION=0.17.1
ZIG_URL=https://ziglang.org/download/$ZIG_VERSION
ZIG_AARCH64_SHA256=75f1bc7a1e9852f17ec9a0c1895f767c4ec56d46bc8a834920eece1d0359dd8d
ZIG_X86_64_SHA256=9af07b20319fbd0c92ee46ad23e81d6a782b1aaea2cfb8dcbff35f1d2c7ddbb7

fail() { echo "zig.sh: $*" >&2; exit 1; }

case $(uname -m) in
    arm64) zig_arch=aarch64 sha256=$ZIG_AARCH64_SHA256 ;;
    x86_64) zig_arch=x86_64 sha256=$ZIG_X86_64_SHA256 ;;
    *) fail "unsupported architecture: $(uname -m)" ;;
esac
name=zig-$zig_arch-macos-$ZIG_VERSION
cache=$(cd "$(dirname "$0")/.." && pwd)/build/zig
mkdir -p "$cache"

if [ ! -x "$cache/$name/zig" ] || [ ! -f "$cache/$name/.verified" ]; then
    tarball=$cache/$name.tar.xz
    if [ ! -f "$tarball" ]; then
        curl -fsSL --retry 3 -o "$tarball.part" "$ZIG_URL/$name.tar.xz" || fail "cannot download $name.tar.xz"
        mv "$tarball.part" "$tarball"
    fi
    if ! (cd "$cache" && echo "$sha256  $name.tar.xz" | shasum -a 256 -c -s); then
        rm -f "$tarball"
        fail "checksum mismatch for $name.tar.xz"
    fi
    rm -rf "$cache/$name"
    tar -xJf "$tarball" -C "$cache"
    [ -x "$cache/$name/zig" ] || fail "$name.tar.xz has no zig"
    echo "$sha256" > "$cache/$name/.verified"
fi
echo "$cache/$name/zig"
