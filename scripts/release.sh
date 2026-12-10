#!/bin/sh
# Build per-architecture release zips into dist/VERSION/.
# Usage: scripts/release.sh VERSION [--publish]
# --publish also creates a draft GitHub release. The owner publishes the draft by hand.
set -eu
cd "$(dirname "$0")/.."

fail() { echo "release.sh: $*" >&2; exit 1; }

[ $# -ge 1 ] && [ $# -le 2 ] || fail "usage: scripts/release.sh VERSION [--publish]"
version=$1
publish=
if [ $# -eq 2 ]; then
    [ "$2" = --publish ] || fail "unknown option: $2"
    publish=1
fi
echo "$version" | grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+' || fail "VERSION must look like 1.2.3, not '$version'"
[ -z "$(git status --porcelain)" ] || fail "commit or stash your changes first; a release is built from a clean tree"

dist=dist/$version
rm -rf "$dist"
mkdir -p "$dist"
for arch in arm64 x86_64; do
    OUT="$dist/$arch" ARCH=$arch VERSION=$version ./build.sh
    ditto -c -k --keepParent "$dist/$arch/Meridian.app" "$dist/Meridian-$version-$arch.zip"
done
(cd "$dist" && shasum -a 256 Meridian-*.zip > SHA256SUMS)
cp build/helpers/arm64/dtach-0.9.tar.gz "$dist/"

if [ -z "$publish" ]; then
    echo "Built $dist. Run again with --publish to create a draft release."
    exit 0
fi

notes=$dist/NOTES.md
cat > "$notes" <<NOTES
Install or update Meridian $version:

\`\`\`sh
curl -fsSL https://raw.githubusercontent.com/katspaugh/meridian/main/install.sh | sh
\`\`\`

Requires macOS 26 or later, plus Claude Code or Codex.

The dtach source code is attached as dtach-0.9.tar.gz, as its license (GPL-2.0-or-later) requires.
NOTES
gh release create "v$version" --draft --target "$(git rev-parse HEAD)" \
    --title "Meridian $version" --notes-file "$notes" \
    "$dist/Meridian-$version-arm64.zip" "$dist/Meridian-$version-x86_64.zip" \
    "$dist/SHA256SUMS" "$dist/dtach-0.9.tar.gz"
echo "Created a draft release for v$version. Publish it on GitHub when ready."
