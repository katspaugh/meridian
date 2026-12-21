#!/bin/bash
# Run build, swap (with Meridian quit), then verify after relaunch. Keep the previous app for rollback.
set -euo pipefail
cd "$(dirname "$0")/../.."
revision=$(git rev-parse HEAD)
out=build/opencode-"$revision"
candidate="$out/Meridian.app"
installed=/Applications/Meridian.app
binary=Contents/MacOS/Meridian
resources=Contents/Resources
plugin="$resources/opencode-plugin/index.js"
process='^/Applications/Meridian.app/Contents/MacOS/Meridian( |$)'
test -z "$(git status --porcelain)"
echo "$revision"
case "${1:-}" in
build)
    test ! -e "$candidate"
    git status --short --branch
    OUT="$out" ./build.sh
    codesign --verify --deep --strict --verbose "$candidate"
    ;;
swap)
    backup=/Applications/.Meridian-backup-before-"$revision".app
    test ! -e "$backup"
    codesign --verify --deep --strict "$candidate"
    ditto "$candidate" "$backup"
    cmp "$candidate/$binary" "$backup/$binary"
    diff -rq "$candidate/$resources" "$backup/$resources"
    if pgrep -f "$process"; then echo "Quit Meridian before swapping bundles." >&2; exit 1; fi
    /usr/bin/python3 -c 'import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
if libc.renamex_np(os.fsencode(sys.argv[1]), os.fsencode(sys.argv[2]), 2):
    raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))' "$backup" "$installed"
    date '+Swapped bundles at %Y-%m-%d %H:%M:%S %z'
    ;;
verify)
    pid=$(pgrep -f "$process")
    ps -o pid=,lstart=,command= -p "$pid"
    inode=$(/usr/sbin/lsof -a -p "$pid" -d txt -Ffin |
        awk '/^i/ {inode=substr($0,2)} $0=="n/Applications/Meridian.app/Contents/MacOS/Meridian" {print inode}')
    echo "Loaded executable inode $inode"
    stat -f 'Installed executable inode %i' "$installed/$binary"
    test "$inode" = "$(stat -f '%i' "$installed/$binary")"
    cmp "$candidate/$binary" "$installed/$binary"
    echo "cmp $binary exit $?"
    diff -rq "$candidate/$resources" "$installed/$resources"
    echo "diff -rq $resources exit $?"
    shasum -a 256 "$candidate/$binary" "$installed/$binary" "$candidate/$plugin" "$installed/$plugin"
    ;;
*)
    echo "Usage: $0 build|swap|verify" >&2
    exit 2
esac
