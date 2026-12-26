#!/bin/bash
# Repeat tests of core/crates/cli/tests/serve.rs with little processor time, as on a busy Mac: two runs at a time at
# background priority. Prints each run's exit status, its counts and any panic.
#   scripts/probes/spool_stress.sh COUNT [FILTER] [BINARY]
# FILTER is `what_hooks` unless given; "" runs the whole file. BINARY is a built test, such as one of an older commit.
set -eu
export FILTER=${2-what_hooks} BINARY=${3-}
if [ -z "$BINARY" ]; then
    cd "$(dirname "$0")/../../core"
    BINARY=$PWD/$(cargo test -j 2 --locked -p meridian-cli --test serve --no-run 2>&1 | sed -n 's/.*(\(.*serve-[0-9a-f]*\))$/\1/p')
fi
one() {
    status=0
    out=$("$BINARY" $FILTER --nocapture 2>&1) || status=$?
    echo "exit $status $(echo "$out" | grep -A1 -E '[0-9]+ kept,|panicked at' | grep -E 'kept,|^[^ ]' | tr '\n' ' ')"
}
export -f one
uptime
seq "$1" | taskpolicy -b xargs -P 2 -I{} bash -c one | sort | awk '{print} /^exit 0/{ok++} END {print ok + 0 " passed, " NR - ok " failed"}'
