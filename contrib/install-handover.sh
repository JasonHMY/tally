#!/bin/sh
# For a machine that may not send to the hub (docs/hub.md, 4): puts the program where the machine that fetches from it
# starts it. No job runs here.
set -eu
umask 077
cd "$(dirname "$0")/.."

base="$HOME/.local/share/tally"
release=

if [ "$#" = 1 ] && [ "$1" = --rollback ]; then
    release=$(readlink "$base/previous") || { echo "No previous release" >&2; exit 1; }
    test -f "$release/collect.py"
elif [ "$#" = 0 ]; then
    commit=$(git rev-parse --verify HEAD)
elif ! { [ "$#" = 1 ] && [ "$1" = --uninstall ]; }; then
    echo "Usage: contrib/install-handover.sh [--rollback | --uninstall]" >&2
    exit 2
fi

mkdir -p "$base/releases"
stage=$(mktemp -d "$base/.install.XXXXXX")
trap 'rm -rf "$stage"' EXIT

if [ "$#" = 0 ]; then
    # The same rule as in install-mac.sh: a folder of this name is never written again.
    list=default
    if [ -f hub.json ]; then
        cp hub.json "$stage/hub.json"
        sum=$(git hash-object "$stage/hub.json")
        list=$(printf %.12s "$sum")
    fi
    release="$base/releases/$commit-$list"
    # The python3 that a command over ssh finds.
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Needs Python 3.10 or newer as python3" >&2; exit 1; }
    # A new one is put together apart: what is installed changes only when this one has counted.
    program=$release
    if [ ! -d "$release" ]; then
        program="$stage/release"
        mkdir "$program"
        git archive --format=tar --output="$stage/release.tar" "$commit" -- . ':(exclude)contrib/compare'
        tar -xf "$stage/release.tar" -C "$program"
        test -f "$program/collect.py"
        if [ -f "$stage/hub.json" ]; then cp "$stage/hub.json" "$program/"; fi
    fi
    # Compiled once, here: it runs with -B and would compile every file each time the other machine asks.
    if [ "$program" != "$release" ] && [ -d "$program/tally" ]; then python3 -I -m compileall -q "$program/tally" >&2; fi
    python3 -I -B "$program/collect.py" --help >/dev/null # a mistake in hub.json shows here
    # Counted now, at low priority: the first time all logs are read, which takes longer than the other machine waits.
    # Nothing is marked by it, so what it writes out is not needed. 3: a run is counting already.
    nice -n 10 python3 -I -B "$program/collect.py" --hand-over >/dev/null || {
        code=$?
        [ "$code" != 3 ] || echo "A run is counting: try again in a few minutes" >&2
        exit "$code"
    }
    if [ "$program" != "$release" ]; then mv "$program" "$release"; fi
fi

switch_link() {
    rm -f "$stage/link"
    ln -s "$1" "$stage/link"
    python3 -I -B -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$stage/link" "$base/$2"
}

old_previous=
if [ -L "$base/previous" ]; then old_previous=$(readlink "$base/previous"); fi
moved=
if [ -L "$base/current" ] && [ "$(readlink "$base/current")" != "$release" ]; then
    switch_link "$(readlink "$base/current")" previous
    moved=1
fi
if [ -z "$release" ]; then
    rm -f "$base/current"
elif ! switch_link "$release" current; then
    # The version before stays the one to go back to.
    if [ -n "$moved" ]; then
        if [ -n "$old_previous" ]; then switch_link "$old_previous" previous; else rm -f "$base/previous"; fi
    fi
    echo "Could not switch to it. What was installed before is as it was." >&2
    exit 1
fi
