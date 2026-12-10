#!/bin/sh
# Install or update Meridian:
#   curl -fsSL https://raw.githubusercontent.com/katspaugh/meridian/main/install.sh | sh
#
# MERIDIAN_VERSION        a version such as 0.2.0 (default: the latest release)
# MERIDIAN_PREFIX         the folder for Meridian.app (default: /Applications, or ~/Applications
#                         when /Applications is not writable)
# MERIDIAN_DOWNLOAD_BASE  where releases are downloaded from
# MERIDIAN_NO_OPEN        set to skip opening Meridian afterwards
set -eu

# Everything runs from main, so a download cut short never runs half a script.
main() {
    base=${MERIDIAN_DOWNLOAD_BASE:-https://github.com/katspaugh/meridian/releases}
    tty=${MERIDIAN_TTY:-/dev/tty}

    arch=$(uname -m)
    # A shell under Rosetta reports x86_64 on Apple silicon.
    if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || true)" = 1 ]; then
        arch=arm64
    fi
    case $arch in
        arm64 | x86_64) ;;
        *) fail "Meridian runs on Apple silicon and Intel Macs, not $arch." ;;
    esac
    macos=$(sw_vers -productVersion 2>/dev/null || echo 0)
    if [ "${macos%%.*}" -lt 26 ] 2>/dev/null; then
        fail "Meridian needs macOS 26 or later. This Mac runs macOS $macos."
    fi

    version=${MERIDIAN_VERSION:-}
    if [ -z "$version" ]; then
        latest=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "$base/latest") \
            || fail "Could not reach $base."
        version=${latest##*/}
    fi
    version=${version#v}
    echo "$version" | grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+' || fail "Could not find a Meridian release to install."

    if [ -n "${MERIDIAN_PREFIX:-}" ]; then
        prefix=$MERIDIAN_PREFIX
    elif [ -w /Applications ]; then
        prefix=/Applications
    else
        prefix=$HOME/Applications
    fi
    mkdir -p "$prefix"
    prefix=$(cd "$prefix" && pwd)
    dest=$prefix/Meridian.app

    tmp=$(mktemp -d)
    trap cleanup EXIT
    trap 'exit 1' INT TERM HUP

    zip=Meridian-$version-$arch.zip
    echo "Downloading Meridian ${version} for ${arch}…"
    curl -fsSL -o "$tmp/$zip" "$base/download/v$version/$zip" || fail "Could not download $zip."
    curl -fsSL -o "$tmp/SHA256SUMS" "$base/download/v$version/SHA256SUMS" || fail "Could not download SHA256SUMS."
    sum=$(awk -v name="$zip" '$2 == name' "$tmp/SHA256SUMS")
    [ -n "$sum" ] || fail "SHA256SUMS has no entry for $zip."
    (cd "$tmp" && echo "$sum" | shasum -a 256 -c -s) || fail "$zip does not match its checksum. Nothing was changed."
    mkdir "$tmp/new"
    ditto -x -k "$tmp/$zip" "$tmp/new" || fail "Could not unpack $zip."
    [ -x "$tmp/new/Meridian.app/Contents/MacOS/Meridian" ] || fail "$zip does not contain Meridian.app."

    if [ -n "$(running)" ]; then
        printf 'Meridian is running. Quit it to update? [y/N] '
        answer=
        read -r answer 2>/dev/null < "$tty" || true
        case $answer in
            y | Y | yes | YES | Yes) ;;
            *) echo; fail "Meridian was not updated." ;;
        esac
        osascript -e "tell application \"$dest\" to quit" > /dev/null || true
        waited=0
        while [ -n "$(running)" ]; do
            [ $waited -lt 30 ] || fail "Meridian did not quit. Quit it and run this command again."
            sleep 1
            waited=$((waited + 1))
        done
    fi

    if [ -e "$dest" ]; then
        mv "$dest" "$tmp/previous.app"
    fi
    if ! mv "$tmp/new/Meridian.app" "$dest"; then
        rm -rf "$dest"
        restore
        fail "Could not install Meridian in $prefix. The previous version was kept."
    fi

    if [ -z "${MERIDIAN_NO_OPEN:-}" ]; then
        open "$dest" || true
    fi
    echo "Meridian $version is installed in $dest."
}

fail() {
    echo "$*" >&2
    exit 1
}

# The running Meridian processes whose executable is the one being replaced.
running() {
    target=$(realpath_dir "$dest/Contents/MacOS")
    [ -n "$target" ] || return 0
    for pid in $(pgrep -x Meridian || true); do
        command=$(ps -o comm= -p "$pid" 2>/dev/null || true)
        case $command in
            */Meridian) [ "$(realpath_dir "${command%/*}")" = "$target" ] && echo "$pid" ;;
        esac
    done
    return 0
}

realpath_dir() {
    (cd "$1" 2>/dev/null && pwd -P) || true
}

# Put the previous app back if it was moved aside and nothing replaced it.
restore() {
    if [ -e "$tmp/previous.app" ] && [ ! -e "$dest" ]; then
        mv "$tmp/previous.app" "$dest"
    fi
}

# Keeps the exit status of whatever ended the script.
cleanup() {
    status=$?
    restore || true
    rm -rf "$tmp"
    exit "$status"
}

main "$@"
