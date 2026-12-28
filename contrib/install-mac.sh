#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")/.."

base="$HOME/.local/share/tally"
label=com.hmy.tally-collect
agents="$HOME/Library/LaunchAgents"
plist="$agents/$label.plist"
domain="gui/$(id -u)"

unload() {
    if ! launchctl bootout "$domain" "$plist" 2>/dev/null &&
        launchctl print "$domain/$label" >/dev/null 2>&1; then
        echo "Could not unload collector" >&2
        exit 1
    fi
}

if [ "$#" = 1 ] && [ "$1" = --uninstall ]; then
    if [ -f "$plist" ]; then
        unload
        mkdir -p "$HOME/.Trash"
        mv "$plist" "$HOME/.Trash/$label-$(date +%s)-$$.plist"
    fi
    exit 0
fi

if [ "$#" = 1 ] && [ "$1" = --rollback ]; then
    release=$(readlink "$base/previous") || { echo "No previous release" >&2; exit 1; }
    test -f "$release/collect.py"
elif [ "$#" = 2 ] && expr "$1" : '[a-z0-9][a-z0-9-]*$' >/dev/null; then
    commit=$(git rev-parse --verify HEAD)
    release="$base/releases/$commit"
else
    echo "Usage: contrib/install-mac.sh DEVICE HUB_URL | --rollback | --uninstall (DEVICE as in hub.json)" >&2
    exit 2
fi

mkdir -p "$base/releases" "$base/logs" "$agents"
stage=$(mktemp -d "$base/.install.XXXXXX")
trap 'rm -rf "$stage"' EXIT

if [ "$1" = --rollback ]; then
    cp "$base/previous.plist" "$stage/job.plist"
else
    if [ ! -d "$release" ]; then
        git archive --format=tar --output="$stage/release.tar" "$commit" -- . ':(exclude)contrib/compare'
        mkdir "$stage/release"
        tar -xf "$stage/release.tar" -C "$stage/release"
        test -f "$stage/release/collect.py"
        mv "$stage/release" "$release"
    fi
    if [ -f hub.json ]; then cp hub.json "$release/"; fi
    # The path of the job stays, whatever version is installed there later.
    for python in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)" none; do
        if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then break; fi
    done
    if [ "$python" = none ]; then echo "Needs Python 3.10 or newer" >&2; exit 1; fi
    "$python" -I -B "$release/collect.py" --help >/dev/null # a mistake in hub.json shows here
    "$python" -I -B - "$release/contrib/launchd/$label.plist.example" "$HOME" "$1" "$2" "$python" "$release/hub.json" > "$stage/job.plist" <<'PY'
import json
import plistlib
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

template, home, device, hub, python, setup = sys.argv[1:]
try:
    url = urlsplit(hub)
    port = url.port
except ValueError:
    sys.exit("Invalid hub address")
if (url.scheme != "https" or not url.hostname or port == 0 or url.username is not None
        or url.path not in ("", "/") or url.query or url.fragment):
    sys.exit("Expected an HTTPS origin")
text = Path(template).read_text().replace("@HOME@", escape(home))
text = text.replace("@DEVICE@", device).replace("@HUB_URL@", escape(hub)).replace("@PYTHON@", escape(python))
job = plistlib.loads(text.encode())
if Path(setup).is_file():
    for name, folders in json.loads(Path(setup).read_text(encoding="utf-8")).get("folders", {}).items():
        job["EnvironmentVariables"][name] = re.sub(r"(^|[,:])~(?=$|[/,:])", lambda found: found[1] + home, folders)
print(plistlib.dumps(job, sort_keys=False).decode(), end="")
PY
fi

switch_link() {
    ln -s "$1" "$stage/link"
    "${python:-python3}" -I -B -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$stage/link" "$base/$2"
}

if [ -f "$plist" ]; then
    unload
    if [ -L "$base/current" ] && [ "$(readlink "$base/current")" != "$release" ]; then
        cp "$plist" "$stage/previous.plist"
        mv "$stage/previous.plist" "$base/previous.plist"
        switch_link "$(readlink "$base/current")" previous
    fi
fi
switch_link "$release" current
mv "$stage/job.plist" "$plist"
launchctl bootstrap "$domain" "$plist"
