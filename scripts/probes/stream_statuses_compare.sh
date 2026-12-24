#!/bin/bash
# What the sidebar shows for every open workstream of a copied list, decided by two commits' Swift code, compared.
# Reaches no GitHub: the pull requests are left out, as when none could be read. A few minutes, for two builds.
#
# Usage: scripts/probes/stream_statuses_compare.sh ROWS_JSON BEFORE [AFTER]
#   ROWS_JSON  the output of `streams.py list` on a scratch home (see state_words_list.py), never the live one's
#   BEFORE     a commit; AFTER defaults to the working tree
set -euo pipefail
rows=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
before=$2
after=${3:-}
cd "$(dirname "$0")/../.."
root=$(pwd)
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
mkdir "$temp/snapshot"
cp "$rows" "$temp/snapshot/rows.json"
echo '{}' > "$temp/snapshot/pulls.json"
statuses() {  # FOLDER OUTPUT
    (cd "$1" && MERIDIAN_STATUS_SNAPSHOT="$temp/snapshot" swift test --filter liveStreamStatuses 2>&1) > "$2.log" || {
        tail -20 "$2.log"; exit 1; }
    grep '^STATUS' "$2.log" | sort > "$2"
}
for side in before after; do
    commit=${!side}
    if [ -z "$commit" ]; then
        statuses "$root" "$temp/$side"
    else
        mkdir "$temp/$side-tree"
        git archive "$commit" | tar -x -C "$temp/$side-tree"
        # A clone of this checkout's build folder, so that only the changed files compile.
        [ -d .build ] && cp -cR .build "$temp/$side-tree/.build"
        statuses "$temp/$side-tree" "$temp/$side"
    fi
    echo "$side (${commit:-working tree}): $(wc -l < "$temp/$side" | tr -d ' ') open workstreams of $(/usr/bin/python3 -c \
        'import json, sys; print(len(json.load(open(sys.argv[1]))))' "$rows") rows"
done
if diff "$temp/before" "$temp/after" > "$temp/diff"; then
    echo "every status is the same"
else
    echo "statuses differ in $(grep -c '^[<>]' "$temp/diff") lines (labels and ids only):"
    grep '^[<>]' "$temp/diff" | cut -c1-40
    exit 1
fi
