#!/bin/sh
# Run the named tests from the working tree against the Sources of an earlier commit (default HEAD~1),
# to show that new tests fail without the change. Usage: scripts/probes/red-on-parent.sh [COMMIT] TEST...
set -u
base=HEAD~1
case "${1:-}" in Tests.*) ;; *) base=$1; shift ;; esac
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
git archive "$base" Sources | tar -x -C "$dir"
cp -R Tests "$dir/"
echo "Sources from $(git rev-parse --short "$base"); Tests from the working tree (HEAD $(git rev-parse --short HEAD))"
cd "$dir" && python3 -m unittest "$@" 2>&1
echo "exit=$?"
