#!/bin/bash
# Reads the + menu of an older commit's own WorkstreamTerminalBar and AgentIcon, as the app built from it shows it.
# Usage: scripts/probes/old_plus_menu.sh CHECKOUT   (a git worktree of the commit, e.g. git worktree add --detach DIR 5370908)
# Opens a borderless window and its menu on screen for about a second.
set -eu
probe="$(cd "$(dirname "$0")" && pwd)/OldPlusMenuProbe.swift"
cd "$1"
echo "checkout at $(git rev-parse --short HEAD)"
cp "$probe" Tests/MeridianTests/OldPlusMenuProbe.swift
trap 'rm -f Tests/MeridianTests/OldPlusMenuProbe.swift' EXIT
swift test --filter oldPlusMenuItems 2>&1 | grep -v -e '^\[[0-9]* */ *[0-9]*\]' -e '^Compiling' -e '^Write' -e '^Emitting'
