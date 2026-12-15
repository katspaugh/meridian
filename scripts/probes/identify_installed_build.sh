#!/bin/bash
# Which commit an installed Meridian.app was built from, read from what it ships.
#
# Usage: scripts/probes/identify_installed_build.sh [App.app] [build-dir.app ...]
#   For every Contents/Resources/*.py in the app, lists the commits among the last 300 on any branch whose
#   Sources/<file> is byte-identical, then the commits that match every file. Prints the running process, the
#   binary's hash beside each build directory given, and the image names in the asset catalog.
set -u
APP=${1:-/Applications/Meridian.app}
shift || true
cd "$(dirname "$0")/../.."

echo "\$ ps -axo pid=,lstart=,command= | grep '$APP/Contents/MacOS/Meridian'"
ps -axo pid=,lstart=,command= | grep -F "$APP/Contents/MacOS/Meridian" | grep -v grep
echo
binaries=("$APP/Contents/MacOS/Meridian")
for build in "$@"; do binaries+=("$build/Contents/MacOS/Meridian"); done
echo "\$ shasum -a 256 ${binaries[*]}"
shasum -a 256 "${binaries[@]}"
echo "\$ stat -f '%Sm %N' $APP/Contents/MacOS/Meridian"
stat -f '%Sm %N' "$APP/Contents/MacOS/Meridian"
echo
commits=$(git rev-list --all --max-count=300)
echo "Python files, each with the commits (of the last 300 on any branch) that carry the same bytes:"
common=""
first=1
for file in "$APP"/Contents/Resources/*.py; do
    name=$(basename "$file")
    blob=$(git hash-object "$file")
    matches=""
    for commit in $commits; do
        [ "$(git rev-parse -q --verify "$commit:Sources/$name" 2>/dev/null)" = "$blob" ] && matches="$matches $commit"
    done
    count=$(wc -w <<<"$matches" | tr -d ' ')
    newest=$(for c in $(echo $matches | cut -d' ' -f1-4); do git rev-parse --short "$c"; done | tr '\n' ' ')
    echo "  $name: $count commits; newest: ${newest:-(no commit)}"
    if [ $first = 1 ]; then common="$matches"; first=0
    else common=$(comm -12 <(tr ' ' '\n' <<<"$common" | sort) <(tr ' ' '\n' <<<"$matches" | sort) | tr '\n' ' '); fi
done
echo "Commits matching every file:"
for c in $common; do git log -1 --format='  %h %ci %s' "$c"; done
[ -z "$(echo $common)" ] && echo "  (none)"
echo
echo "\$ xcrun assetutil --info $APP/Contents/Resources/Meridian_Meridian.bundle/Contents/Resources/Assets.car | grep '\"Name\"' | sort | uniq -c"
xcrun assetutil --info "$APP/Contents/Resources/Meridian_Meridian.bundle/Contents/Resources/Assets.car" 2>/dev/null \
    | grep '"Name"' | sort | uniq -c
