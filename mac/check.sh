#!/bin/sh
# Starts the built app with an empty home folder and waits for the page of its own server.   sh mac/check.sh [APP]
set -eu
app="${1:-$(dirname "$0")/build/Tally.app}" port=47890
home="$(mktemp -d)"
HOME="$home" CFFIXED_USER_HOME="$home" "$app/Contents/MacOS/Tally" -address https:// -example NO -port "$port" & pid=$!
trap 'kill $pid 2>/dev/null; wait $pid 2>/dev/null || true; rm -rf "$home"' EXIT
for _ in $(seq 60); do
  if curl -fs "http://127.0.0.1:$port/" | grep -q '<title>Tally' && curl -fs "http://127.0.0.1:$port/api/config" >/dev/null; then echo "The app shows its own page"; exit 0; fi
  sleep 0.5
done
echo "No page from the app" >&2
find "$home" -name Tally.log -exec cat {} + >&2
exit 1
