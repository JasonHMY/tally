#!/bin/sh
# Starts the built app with an empty home folder and waits for the page of its own server.   sh mac/check.sh [APP]
# What is started is a copy: under a name of its own, without widgets and shared folder, and with nothing of this shell's
# environment. So it reads no real records and keeps nothing where an installed Tally does.
# The answer has to come from the app started here, or from its server, and say the app's version.
# TALLY_CHECK_WAIT: the seconds it has for that (180: a busy Mac takes long over a first start).
# TALLY_CHECK_PORTS: other ports than the app's own to try. Only for a test of this script, whose apps take any.
set -eu
app="${1:-$(dirname "$0")/build/Tally.app}" wait=${TALLY_CHECK_WAIT:-180}
version="$(plutil -extract CFBundleShortVersionString raw "$app/Contents/Info.plist")" || { echo "No version in $app" >&2; exit 1; }
# What has to be in every app that is handed on (docs/privacy.md).
has() { [ -s "$1/$2" ] || { echo "No $2 in $1" >&2; exit 1; }; }
has "$app/Contents/Resources" PrivacyInfo.xcprivacy
has "$app/Contents/Resources" report-list.json
for one in "$app"/Contents/PlugIns/*.appex; do [ ! -d "$one" ] || has "$one/Contents/Resources" PrivacyInfo.xcprivacy; done
[ -x /usr/sbin/lsof ] || { echo "No lsof to see whose answer it is" >&2; exit 1; }
ask() { curl -s --noproxy '*' --connect-timeout 2 "$@"; }

# One of the ports the app takes (Source.freePort) on which nobody answers: curl's 7 is "nobody there".
port=
for p in ${TALLY_CHECK_PORTS:-47890 $(seq 47877 47896)}; do
  code=0; ask -o /dev/null --max-time 5 "http://127.0.0.1:$p/" || code=$?
  if [ "$code" = 7 ]; then port=$p; break; fi
done
[ -n "$port" ] || { echo "Every port the app could take is in use" >&2; exit 1; }

home="$(mktemp -d)" pid=
# The settings of an app are kept under its identifier, wherever its home folder is said to be.
own=com.jasonhmy.tally.check copy="$home/Tally.app"
forget() { defaults delete "$own" > /dev/null 2>&1 || true; rm -f "$HOME/Library/Preferences/$own.plist"; } # delete leaves an empty file
alive() { case "$(ps -o stat= -p "$pid" 2>/dev/null)" in ''|Z*) return 1 ;; esac; }
end() {
  if [ -n "$pid" ]; then
    kids="$(pgrep -P "$pid" || true)"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 50); do alive || break; sleep 0.1; done
    # shellcheck disable=SC2086
    kill -9 "$pid" $kids 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
  forget
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -u "$copy" > /dev/null 2>&1 || true
  rm -rf "$home"
}
trap end EXIT

ditto "$app" "$copy"
rm -rf "$copy/Contents/PlugIns"
plutil -replace CFBundleIdentifier -string "$own" "$copy/Contents/Info.plist"
for key in TallyGroup CFBundleURLTypes; do plutil -remove "$key" "$copy/Contents/Info.plist" 2>/dev/null || true; done
# Only the outside is signed again: the Python inside keeps its signature, and the rules it runs under.
codesign --force --sign - "$copy" 2> "$home/signing" || { cat "$home/signing" >&2; exit 1; }
forget
env -i HOME="$home" CFFIXED_USER_HOME="$home" PATH=/usr/bin:/bin:/usr/sbin:/sbin TMPDIR="${TMPDIR:-/tmp}" USER="${USER:-}" LOGNAME="${LOGNAME:-}" \
  "$copy/Contents/MacOS/Tally" -address https:// -example NO -report.on NO -port "$port" > "$home/output" 2>&1 & pid=$!

fail() {
  kept="$(mktemp "${TMPDIR:-/tmp}/tally-check.XXXXXX")"
  {
    echo "$1"
    echo "app $app, version $version, port $port, process $pid"
    echo "-- listening on the port:"; /usr/sbin/lsof -nP -iTCP:"$port" -sTCP:LISTEN || echo "nobody"
    echo "-- the app said:"; cat "$home/output"
    echo "-- its log:"; find "$home" -name Tally.log -exec cat {} +
  } > "$kept" 2>&1
  cat "$kept" >&2
  echo "Kept in $kept" >&2
  exit 1
}
# Whoever listens is this app or a child of it.
ours() {
  owners="$(/usr/sbin/lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true)"
  [ -n "$owners" ] || return 1
  for owner in $owners; do
    [ "$owner" = "$pid" ] || [ "$(ps -o ppid= -p "$owner" | tr -d ' ')" = "$pid" ] || fail "Port $port is answered by process $owner, which is not this app"
  done
}

deadline=$(($(date +%s) + wait))
while :; do
  alive || fail "The app ended"
  left=$((deadline - $(date +%s)))
  [ "$left" -gt 0 ] || fail "No page from the app in $wait seconds"
  [ "$left" -lt 10 ] || left=10 # for one question
  if ours && ask -f --max-time "$left" "http://127.0.0.1:$port/" | grep -q '<title>Tally' &&
     ask -f -o /dev/null --max-time "$left" "http://127.0.0.1:$port/api/config" &&
     health="$(ask -f --max-time "$left" "http://127.0.0.1:$port/api/health")" && ours; then
    said="$(printf %s "$health" | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p')"
    [ "$said" = "$version" ] || fail "The server says it is version '$said', the app is $version"
    echo "The app shows its own page (version $version)"
    exit 0
  fi
  sleep 0.5
done
