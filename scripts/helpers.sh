#!/bin/sh
# Fetch the pinned bd and build the pinned dtach for one architecture.
# Usage: scripts/helpers.sh ARCH OUTDIR    (ARCH is arm64 or x86_64)
# Writes OUTDIR/{bd,dtach,beads-LICENSE,dtach-COPYING,dtach-0.9.tar.gz}.
# Downloads and builds are cached in build/helpers/ARCH/ and checked again on every run.
set -eu

BEADS_VERSION=1.3.4
BEADS_URL=https://github.com/steveyegge/beads/releases/download/v$BEADS_VERSION
BEADS_ARM64_SHA256=b08a9c15bff80c42235f32946f94a6566a7d90944fe8afe45f3fd2f350596cdb
BEADS_AMD64_SHA256=05e713a2da8eeaba40b924184735d9a34d2da8669e4d3ac50cc716605ba10640
DTACH_VERSION=0.9
DTACH_URL=https://downloads.sourceforge.net/project/dtach/dtach/$DTACH_VERSION/dtach-$DTACH_VERSION.tar.gz
DTACH_SHA256=32e9fd6923c553c443fab4ec9c1f95d83fa47b771e6e1dafb018c567291492f3

fail() { echo "helpers.sh: $*" >&2; exit 1; }

[ $# -eq 2 ] || fail "usage: scripts/helpers.sh arm64|x86_64 OUTDIR"
arch=$1
out=$2
case $arch in
    arm64) beads_arch=arm64 beads_sha256=$BEADS_ARM64_SHA256 ;;
    x86_64) beads_arch=amd64 beads_sha256=$BEADS_AMD64_SHA256 ;;
    *) fail "unsupported architecture: $arch" ;;
esac
beads_tarball=beads_${BEADS_VERSION}_darwin_$beads_arch.tar.gz
dtach_tarball=dtach-$DTACH_VERSION.tar.gz

cache=$(cd "$(dirname "$0")/.." && pwd)/build/helpers/$arch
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
    flags="-arch $arch -mmacosx-version-min=15.0"
    (
        cd "$work/dtach-$DTACH_VERSION"
        ./configure CFLAGS="-O2 $flags" LDFLAGS="$flags" --host="$arch-apple-darwin" >/dev/null
        make >/dev/null
    )
    cp "$work/dtach-$DTACH_VERSION/COPYING" "$cache/dtach-COPYING"
    cp "$work/dtach-$DTACH_VERSION/dtach" "$cache/dtach"
    rm -rf "$work"
fi

for tool in bd dtach; do
    archs=$(lipo -archs "$cache/$tool")
    [ "$archs" = "$arch" ] || fail "$tool is built for '$archs', not $arch"
done

cp "$cache/bd" "$cache/dtach" "$cache/beads-LICENSE" "$cache/dtach-COPYING" "$cache/$dtach_tarball" "$out/"
