#!/bin/sh
# Every test file at the same time, each in its own process.
cd "$(dirname "$0")" || exit 1
for f in tests/test_*.py; do basename "$f" .py; done | xargs -P 6 -I{} sh -c 'out=$(nice python3 -m unittest tests.{} 2>&1) && echo "ok   {} $(echo "$out" | grep ^Ran)" || { echo "$out"; echo "FAIL {}"; exit 1; }'
