"""Augment's Auggie CLI, two generations.

Version 1 is built on Pi: ~/.augment/sessions-v2/--<folder>--/*.jsonl in Pi's tree format. Before that:
~/.augment/sessions/<id>.json, one `token_usage` per answer, input without cache. Both checked against the npm
packages @augmentcode/auggie 1.3.1 and 0.37.1. Moving to version 1 does not copy the old numbers over.

The four counts stand beside each other, so input holds no cache: 1.3.1 auggie-v2.mjs line 307 adds them up as
`totalTokens`; 0.37.1 augment.mjs line 4124 (`ONe`) makes the size of a context of input, cache read and cache creation.

A turn the user interrupted is stored with `completed: false`, and counts when it carries a `token_usage`: that is the
server's report for the request (0.37.1 augment.mjs line 4278, `interrupt` calls `pushExchange(!1)` with the nodes
received), and Augment's own session analysis adds up every exchange's `token_usage`, completed or not (line 6630).
Only the history sent back to the model leaves such turns out.

Limit: an answer can carry several `token_usage` nodes, all from one request (a retry starts them anew, 0.37.1 line
4287), and the last one with a count is taken. The maker's code does not say what they are: its session figures add
them up (lines 6630 and 7021), while what reads the stream lets a later one replace the earlier (1.3.1 line 307, field
by field; 0.37.1 lines 4287 and 5867). If they are separate amounts, less is counted than was used.

No titles: when naming a session fails, both versions save the start of the first message as its name (1.3.1
`generateSessionName`, 0.37.1 `Agr`), and the file does not tell the two apart.
"""

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .pi import _ingest_pi_tree
from .utils import count, dedupe_paths, env_paths, file_signature, garbled, iso_ms, json_object

MAX_BYTES = 64 << 20  # an old session is one JSON file, read whole: a larger one is left unread


def discover_roots(custom_roots=None):
    """Augment's home folders."""
    if custom_roots is not None:
        return dedupe_paths(custom_roots)
    raw = []
    for var in ("TALLY_AUGGIE_DIR", "AUGGIE_CODING_AGENT_DIR", "AUGMENT_CACHE_DIR"):
        raw += env_paths(var)
    return dedupe_paths(raw + [HOME / ".augment"])


SOURCE_META = [{
    "id": "auggie", "label": "Auggie", "paths_fn": discover_roots, "checked": "code",
    "missing": "无本地会话日志", "missing_en": "No local session logs found",
}]


def _answer_usage(exchange):
    """The last usage an answer's nodes report."""
    found = None
    for node in exchange.get("response_nodes") or []:
        usage = node.get("token_usage") if isinstance(node, dict) else None
        keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
        if isinstance(usage, dict) and not garbled(usage, keys):
            tokens = [count(usage.get(k)) for k in keys]
            if any(tokens):
                found = tokens
    return found


def _rows(session, sid):
    agent_state = session.get("agentState")
    fallback = agent_state.get("modelId") if isinstance(agent_state, dict) else None
    for item in session.get("chatHistory") or []:
        exchange = item.get("exchange") if isinstance(item, dict) else None
        if not isinstance(exchange, dict) or item.get("source") == "remote" or not exchange.get("request_id"):
            continue
        tokens = _answer_usage(exchange)
        ms = iso_ms(item.get("finishedAt"))
        if tokens and ms:
            model = str(exchange.get("model_id") or fallback or "unknown")
            yield make_event("auggie:%s" % exchange["request_id"], "auggie", sid, "Auggie", "augment", model, "turn",
                             ms, *tokens)


def ingest(conn, roots=None):
    total = {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    for root in discover_roots(roots):
        tree = _ingest_pi_tree(conn, root / "sessions-v2", source="auggie", agent="Auggie", titles=False)
        for k in total:
            total[k] += tree[k]
        for path in sorted(root.glob("sessions/*.json")):
            total["files"] += 1
            key = "auggie_json_v1:" + str(path)
            try:
                signature = file_signature(path)
                if meta_json(conn, key) == signature or path.stat().st_size > MAX_BYTES:
                    continue
                session = json_object(path.read_bytes())
            except OSError:
                continue
            if session is None:
                continue
            sid = str(session.get("sessionId") or path.stem)
            rows = [row for row in _rows(session, sid)
                    if not conn.execute("SELECT 1 FROM events WHERE id=? AND session<>?", (row[0], sid)).fetchone()]
            if rows:
                insert_events(conn, rows)
                upsert_sessions(conn, [("auggie", sid, "", "")])
                total["events"] += len(rows)
                total["sessions"] += 1
            meta_set_json(conn, key, signature)
    return total
