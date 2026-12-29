#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")/.."

base="$HOME/.local/share/tally"
agents="$HOME/Library/LaunchAgents"
domain="gui/$(id -u)"

usage() {
    echo "Usage: contrib/install-mac.sh DEVICE HUB_URL [--from HOST [--ssh-config FILE]] | --rollback [DEVICE] | --uninstall [DEVICE]" >&2
    echo "DEVICE as in hub.json. With --from: the job that sends for a machine that may not (docs/hub.md, 4)." >&2
    exit 2
}

# What is done, and for which machine that is fetched from (empty: the job that sends this Mac's own usage).
host=
ssh_config=
device=
case "${1:-}" in
--rollback | --uninstall)
    action=$1
    [ "$#" -le 2 ] || usage
    if [ "$#" = 2 ]; then device=$2; expr "$device" : '[a-z0-9][a-z0-9-]*$' >/dev/null || usage; fi
    ;;
*)
    action=install
    if { [ "$#" = 4 ] || { [ "$#" = 6 ] && [ "$5" = --ssh-config ]; }; } && [ "$3" = --from ]; then
        device=$1
        host=$4
        case $host in '' | -* | *[!A-Za-z0-9_.@-]*) usage ;; esac
        if [ "$#" = 6 ]; then  # named where it is, not copied: whoever looks after it may change it
            ssh_config=$6
            case $ssh_config in /*) test -f "$ssh_config" || usage ;; *) usage ;; esac
        fi
    elif [ "$#" != 2 ]; then
        usage
    fi
    expr "$1" : '[a-z0-9][a-z0-9-]*$' >/dev/null || usage
    ;;
esac

# Each job has its own version, job file and logs: what is done to one leaves the other as it is. The releases are shared.
if [ -n "$device" ]; then
    job="$base/relay/$device"
    label="com.hmy.tally-relay.$device"
else
    job="$base"
    label=com.hmy.tally-collect
fi
plist="$agents/$label.plist"

kept= # the job could not be stopped
unload() {
    if ! launchctl bootout "$domain" "$plist" 2>/dev/null &&
        launchctl print "$domain/$label" >/dev/null 2>&1; then
        echo "Could not unload collector" >&2
        kept=1
        exit 1
    fi
}

# While a change is made, $job/undo holds what was there before it: the two links and the two job files, as far as there
# were any. It is put in place whole, and taken away only when the change is through or all is back, so a run that
# finds it knows that the one before did not finish.

# Back to that. Nothing in undo is used up: this may be cut short and done again. 1: the job did not load, 2: a file.
put_back() {
    launchctl bootout "$domain" "$plist" 2>/dev/null || :
    for name in current previous; do
        if [ -L "$job/undo/$name" ]; then ln -sfn "$(readlink "$job/undo/$name")" "$job/$name" || return 2
        else rm -f "$job/$name" || return 2; fi
    done
    if [ -f "$job/undo/previous.plist" ]; then cp "$job/undo/previous.plist" "$job/previous.plist" || return 2
    else rm -f "$job/previous.plist" || return 2; fi
    if [ -f "$job/undo/plist" ]; then
        cp "$job/undo/plist" "$plist" || return 2
        # Only a load that succeeds counts: what is listed may be the job that is just ending.
        launchctl bootstrap "$domain" "$plist" 2>/dev/null || { sleep 2; launchctl bootstrap "$domain" "$plist"; } || return 1
    else
        rm -f "$plist" || return 2
    fi
}

forget() {
    gone=$(mktemp -d "$base/.install.XXXXXX")
    mv "$job/undo" "$gone/"
    rm -rf "$gone"
}

unsure=
if [ -d "$job/undo" ]; then
    echo "A run before this one did not finish. First what was there before it is put back." >&2
    status=0
    put_back || status=$?
    case $status in
    0) forget ;;
    1)
        unsure=1 # the files are back: go on, as what is asked for now may well load
        echo "It could not be confirmed that the old job is running again." >&2
        ;;
    *)
        echo "It could not be put back. Run this again." >&2
        exit 1
        ;;
    esac
fi

if [ "$action" = --uninstall ]; then
    if [ -f "$plist" ]; then
        unload
        mkdir -p "$HOME/.Trash"
        mv "$plist" "$HOME/.Trash/$label-$(date +%s)-$$.plist"
    fi
    if [ -d "$job/undo" ]; then forget; fi
    exit 0
fi

if [ "$action" = --rollback ]; then
    release=$(readlink "$job/previous") || { echo "No previous release" >&2; exit 1; }
    test -f "$release/collect.py"
fi

mkdir -p "$base/releases"
stage=$(mktemp -d "$base/.install.XXXXXX")
trap 'rm -rf "$stage"' EXIT

if [ "$action" = install ]; then
    commit=$(git rev-parse --verify HEAD)
    # A folder of this name is never written again, as another job may be running it: another list, another folder.
    # The list is copied once: what is named after and what is installed are that copy, whatever is edited meanwhile.
    list=default
    if [ -f hub.json ]; then
        cp hub.json "$stage/hub.json"
        sum=$(git hash-object "$stage/hub.json")
        list=$(printf %.12s "$sum")
    fi
    release="$base/releases/$commit-$list"
fi

if [ "$action" = --rollback ]; then
    cp "$job/previous.plist" "$stage/job.plist"
else
    # A new one is put together apart, and takes its place only when it has passed.
    program=$release
    if [ ! -d "$release" ]; then
        program="$stage/release"
        mkdir "$program"
        git archive --format=tar --output="$stage/release.tar" "$commit" -- . ':(exclude)contrib/compare'
        tar -xf "$stage/release.tar" -C "$program"
        test -f "$program/collect.py"
        if [ -f "$stage/hub.json" ]; then cp "$stage/hub.json" "$program/"; fi
    fi
    # The path of the job stays, whatever version is installed there later.
    for python in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)" none; do
        if "$python" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then break; fi
    done
    if [ "$python" = none ]; then echo "Needs Python 3.10 or newer" >&2; exit 1; fi
    # Compiled once, here: the job runs with -B and would compile every file in every round.
    if [ "$program" != "$release" ] && [ -d "$program/tally" ]; then "$python" -I -m compileall -q "$program/tally" >&2; fi
    "$python" -I -B "$program/collect.py" --help >/dev/null # a mistake in hub.json shows here
    "$python" -I -B "$program/collect.py" --device "$1" --help >/dev/null # hub.json has to name it
    "$python" -I -B - "$program/contrib/launchd/com.hmy.tally-collect.plist.example" "$HOME" "$1" "$2" "$python" "$program/hub.json" "$host" "$ssh_config" > "$stage/job.plist" <<'PY'
import json
import plistlib
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

template, home, device, hub, python, setup, host, ssh_config = sys.argv[1:]
try:
    url = urlsplit(hub)
    port = url.port
except ValueError:
    sys.exit("Invalid hub address")
if (url.scheme != "https" or not url.hostname or port == 0 or url.username is not None
        or url.path not in ("", "/") or url.query or url.fragment):
    sys.exit("Expected an HTTPS origin")
text = Path(template).read_text()
if host:  # the same job under its own name, with a version and logs of its own
    text = text.replace("com.hmy.tally-collect", "com.hmy.tally-relay." + device)
    for part in ("current/", "logs/"):
        text = text.replace("/.local/share/tally/" + part, "/.local/share/tally/relay/%s/%s" % (device, part))
text = text.replace("@HOME@", escape(home))
text = text.replace("@DEVICE@", device).replace("@HUB_URL@", escape(hub)).replace("@PYTHON@", escape(python))
job = plistlib.loads(text.encode())
if host:
    job["ProgramArguments"] += ["--from", host] + (["--ssh-config", ssh_config] if ssh_config else [])
    job["EnvironmentVariables"]["PATH"] = "/usr/bin:/bin"  # the system's ssh, as it is tried by hand
elif Path(setup).is_file():  # folders to read: the job that fetches reads none
    for name, folders in json.loads(Path(setup).read_text(encoding="utf-8")).get("folders", {}).items():
        job["EnvironmentVariables"][name] = re.sub(r"(^|[,:])~(?=$|[/,:])", lambda found: found[1] + home, folders)
print(plistlib.dumps(job, sort_keys=False).decode(), end="")
PY
    # It passed: only now does anything that is installed change.
    if [ "$program" != "$release" ]; then mv "$program" "$release"; fi
fi
mkdir -p "$job/logs" "$agents"

# Everything the change needs is made while the old job still runs. After that only names move, and `launchctl`.
rename() {
    "${python:-python3}" -I -B -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$1" "$2"
}

old_current=
mkdir "$stage/undo"
if [ -L "$job/current" ]; then old_current=$(readlink "$job/current"); ln -s "$old_current" "$stage/undo/current"; fi
if [ -L "$job/previous" ]; then ln -s "$(readlink "$job/previous")" "$stage/undo/previous"; fi
if [ -f "$job/previous.plist" ]; then cp "$job/previous.plist" "$stage/undo/previous.plist"; fi
if [ -f "$plist" ]; then cp "$plist" "$stage/undo/plist"; fi
ln -s "$release" "$stage/new.current"
upgrade=
if [ -f "$plist" ] && [ -n "$old_current" ] && [ "$old_current" != "$release" ]; then
    upgrade=1
    cp "$plist" "$stage/previous.plist"
    ln -s "$old_current" "$stage/new.previous"
fi

# Should any step from here on fail.
failed_so() {
    set +e
    trap '' HUP INT TERM
    [ -d "$job/undo" ] || return 0
    if [ -n "$kept" ] && [ -z "$unsure" ]; then
        forget
        echo "Nothing was changed: the job was never stopped." >&2
    elif [ -z "$kept" ] && put_back; then
        forget
        echo "That failed. What was installed before has been put back." >&2
    else
        echo "That failed, and it could not be confirmed that the old job is running again. Run the install again." >&2
    fi
}

undo=
trap 'code=$?; if [ -n "$undo" ]; then failed_so; fi; rm -rf "$stage"; exit "$code"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# One that is there still was put back a moment ago and holds the same as this one.
if [ ! -d "$job/undo" ]; then mv "$stage/undo" "$job/undo"; fi
undo=1
if [ -f "$plist" ]; then unload; fi
if [ -n "$upgrade" ]; then
    mv "$stage/previous.plist" "$job/previous.plist"
    rename "$stage/new.previous" "$job/previous"
fi
rename "$stage/new.current" "$job/current"
rm -f "$job/next-run" # the new job runs at once
mv "$stage/job.plist" "$plist"
launchctl bootstrap "$domain" "$plist"
forget
undo=
