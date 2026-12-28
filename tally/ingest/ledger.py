"""Optional: headless runs that leave no log, from ~/.agents/ledger/dispatch-*.jsonl, a line per run by the script that
started it. Without that folder there is nothing to read.

Codex started with --ephemeral and Claude Code with --no-session-persistence keep nothing of their own, so that line is
all there is of them. A run is the sum of its calls: a "session" row, which no price takes for one long prompt. The line
format and what stays unknown: docs/counting.md.

How the id and the values are made from a line must never change: a hub has rows of such lines from before there was
this reader, and any other id would count those runs again.
"""

import hashlib
from datetime import datetime

from ..config import HOME
from ..db import make_event, meta_json, meta_set_json
from .claude import _MODEL_NAME
from .logs import ODD, insert_larger, json_object, number, text
from .utils import LineScan

# What the short names meant in November 2026. A later one keeps its bare name: what it stands for changes.
NOVEMBER = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}
_TOKENS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")


def _row(raw):
    """The row of one line of the ledger, or None for one that is no run of Codex or Claude Code, or used nothing.

    Of the line only the time, the model, the numbers and the cost are taken: the rest can hold private words.
    """
    run = json_object(raw)
    if run is None or run.get("provider") not in (None, "", "codex", "claude", "anthropic"):
        return None  # other tools have logs of their own
    codex = run.get("provider") == "codex"
    inp, read, written, output = (number(run.get(name)) for name in _TOKENS)
    if codex:  # OpenAI counts what was read from the cache, and written to it, inside input_tokens
        inp = max(0, inp - read - written)
    # What was billed. Codex's figure is from a price list, and an "estimated" one is the budget of the run.
    cost = None if codex or run.get("estimated") else run.get("cost_usd")
    if not (inp or read or written or output or type(cost) in (int, float) and cost > 0):
        return None  # a refused call, a test of the script
    ts = run.get("ts")
    model = text(run.get("model")).partition("[")[0]  # "[1m]" is the size of its window
    if not _MODEL_NAME.fullmatch(model):
        model = "unknown"
    elif ts.startswith("2026-11"):
        model = NOVEMBER.get(model, model)
    session = "dispatch-" + hashlib.sha256(raw).hexdigest()[:16]
    source, agent, provider = ("codex", "Codex", "openai") if codex else ("claude", "Claude Code", "anthropic")
    # Without an offset the time is this machine's local one, as the script wrote it (iso_ms would take it for UTC).
    ms = int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)
    event_id = "codex:%s:run:%s" % (session, model) if codex else "claude:run:%s:%s" % (session, model)
    return make_event(event_id, source, session, agent, provider, model, "session", ms, inp, read, written, output,
                      reported_cost=cost)


def ingest(conn, roots=None):
    """Every dispatch-*.jsonl of the ledger's folder, also one copied from another machine: a line has the same id
    everywhere, and the hub gives it to one of them."""
    files = events = 0
    for path in [p for root in roots or [HOME / ".agents/ledger"] for p in sorted(root.glob("dispatch-*.jsonl"))]:
        key = "ledger_file_v1:" + str(path)
        found = {}
        try:
            lines = LineScan(path, meta_json(conn, key) or {"offset": 0})
            files += 1
            if not lines.changed:
                continue
            for raw in lines:
                try:
                    row = _row(raw.rstrip(b"\r\n"))
                except (*ODD, OSError, RecursionError):  # that line, not the file
                    continue
                if row:
                    found[row[0]] = row
        except OSError:
            continue
        insert_larger(conn, found.values())  # what is stored already is left as it is
        meta_set_json(conn, key, lines.mark)
        events += len(found)
    return {"files": files, "events": events}
