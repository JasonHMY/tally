"""Amp (`ampcode`) ingestor: ~/.local/share/amp/threads/*.json (usageLedger + messages fallback).

The ledger and the messages tell of the same calls, and either may hold only part of them. So they are paired call by
call, by message id or equal input and output, and the ledger's telling stands for the pair. Limit: a call the two
tell with other numbers and no id in common counts twice.
"""

import json
from pathlib import Path

from ..config import HOME
from ..db import amount, insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (
    dedupe_paths, env_paths, file_signature, moment, name_of, one_record, platform_data_candidates, stated_total, text_of,
    timed, token_count, xdg_config_home,
)


def discover_roots(custom_roots=None):
    """Discover Amp thread directories across XDG, Windows, AMP_DATA_DIR, and amp-cache."""
    if custom_roots is not None:
        raw = [custom_roots] if isinstance(custom_roots, (str, Path)) else list(custom_roots)
        return dedupe_paths(
            (p if p.name == "threads" else (p / "threads" if (p / "threads").is_dir() else p))
            for p in dedupe_paths(raw)
        )
    candidates = []
    for var in ("TALLY_AMP_DIRS", "AMP_DATA_DIR"):
        for p in env_paths(var):
            candidates.append(p if p.name == "threads" else (p / "threads"))
    candidates.extend(platform_data_candidates("amp/threads", HOME))
    candidates.append(xdg_config_home(HOME) / "tokscale/amp-cache/threads")
    candidates.append(HOME / ".config/tokscale/amp-cache/threads")
    return dedupe_paths(candidates)


SOURCE_META = [
    {
        "id": "amp",
        "label": "Amp",
        "paths_fn": discover_roots,
        "missing": "无本地线程记录",
        "missing_en": "No local thread files found",
    }
]


def _parse_amp_usage(obj):
    if not isinstance(obj, dict):
        return None
    inp = token_count(obj.get("inputTokens") or obj.get("input_tokens"))
    out = token_count(obj.get("outputTokens") or obj.get("output_tokens"))
    cw = token_count(obj.get("cacheCreationInputTokens") or obj.get("cache_creation_input_tokens"))
    cr = token_count(obj.get("cacheReadInputTokens") or obj.get("cache_read_input_tokens"))
    total = stated_total(obj.get("totalTokens") or obj.get("total_tokens"))
    if (cr or cw) and total > 0 and (inp + out) == total:
        inp = max(0, inp - cr - cw)
    cost = None
    for ck in ("costUsd", "cost_usd", "cost"):
        cv = amount(obj.get(ck))
        if cv:
            cost = cv
            break
    if not (inp or out or cw or cr or cost is not None):
        return None
    return inp, cr, cw, out, cost


def _extract_project(data):
    for key in ("cwd", "workspacePath", "workingDirectory"):
        val = data.get(key)
        if isinstance(val, str) and text_of(val).strip():
            return val.strip()
    env = data.get("env")
    if isinstance(env, dict):
        initial = env.get("initial")
        if isinstance(initial, dict):
            trees = initial.get("trees")
            if isinstance(trees, list) and trees:
                first = trees[0]
                if isinstance(first, dict) and isinstance(first.get("uri"), str):
                    from .utils import parse_file_uri

                    return text_of(parse_file_uri(first["uri"]))
    return ""


def _ids(*values):
    return {str(v) for v in values if v is not None}


def _pair(messages, ledger):
    """{message row: ledger row} for the calls both tell of. Each is (row id, (input, output), ids it goes by)."""
    left, pairs = list(ledger), {}
    for same in (lambda m, e: m[2] & e[2], lambda m, e: m[1] == e[1]):
        for message in messages:
            hit = None if message[0] in pairs else next((e for e in left if same(message, e)), None)
            if hit:
                pairs[message[0]] = hit[0]
                left.remove(hit)
    return pairs


def _store(conn, sid, events, messages, ledger):
    """Add one file's calls to a thread. A thread may be spread over several files, so rows are only added or updated,
    and a message's row is taken back only for the ledger entry that tells of the same call."""
    events = [e for e in events if e[9]]  # one that is no row (db.make_event) takes no other's place
    here = {e[0] for e in events}
    messages, ledger = ([entry for entry in found if entry[0] in here] for found in (messages, ledger))
    prefix = "amp:%s:" % sid
    counted = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT id, input, output FROM events WHERE id>=? AND id<? AND calls>0", (prefix, "amp:%s;" % sid))}

    def before(kind, present):  # rows counted earlier that this file does not hold
        here = {entry[0] for entry in present}
        return [(k, v, {k[len(prefix) + 2:]}) for k, v in counted.items()
                if k.startswith(prefix + kind) and k not in here]

    pairs = _pair(messages, ledger + before("l:", ledger))
    new = [e for e in ledger if e[0] not in counted and e[0] not in pairs.values()]
    taken = list(pairs) + list(_pair(before("m:", messages), new))
    conn.executemany("DELETE FROM events WHERE id=?", [(key,) for key in taken])
    insert_events(conn, [e for e in events if e[0] not in pairs])


def ingest(conn, roots=None):
    """Ingest Amp thread JSON files incrementally by file signature."""
    active_roots = [r for r in discover_roots(custom_roots=roots) if r.is_dir()]
    if not active_roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    files = []
    seen_real = set()
    for root in active_roots:
        try:
            for jf in sorted(root.glob("*.json")):
                if not jf.is_file():
                    continue
                try:
                    real = str(jf.resolve())
                except OSError:
                    real = str(jf)
                if real in seen_real:
                    continue
                seen_real.add(real)
                files.append(jf)
        except OSError:
            continue

    total_events = 0
    seen_sessions = set()
    for path in files:
        try:
            sig = file_signature(path)
        except OSError:
            continue
        meta_key = "amp_thread_v2:" + str(path)  # v2: every file of a thread counts
        if meta_json(conn, meta_key) == sig:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict):
            meta_set_json(conn, meta_key, sig)
            continue

        sid = text_of(data.get("id")) or path.stem
        title = text_of(data.get("title")).strip()
        project = _extract_project(data)
        try:
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0
        default_ms = 0
        with one_record(conn, "amp"):
            default_ms = moment(data.get("created") or data.get("createdAt") or data.get("updatedAt"))
        default_ms = default_ms or fallback_ms

        events, in_ledger, in_messages = [], [], []
        ledger = data.get("usageLedger")
        ledger_events = ledger.get("events") if isinstance(ledger, dict) else None
        if isinstance(ledger_events, list):
            for idx, ev in enumerate(ledger_events):
                if not isinstance(ev, dict):
                    continue
                with one_record(conn, "amp"):
                    parsed = _parse_amp_usage(ev)
                    if parsed is None:
                        continue
                    inp, cr, cw, out, cost = parsed
                    model = name_of(ev.get("model")).strip() or "unknown"
                    ts_ms = moment(ev.get("timestamp")) or default_ms
                    ev_id = "amp:%s:l:%s" % (sid, name_of(ev.get("id")) or idx)
                    events.append(timed(make_event(
                        ev_id, "amp", sid, "Amp", "anthropic", model, "turn",
                        ts_ms, inp, cr, cw, out, reported_cost=cost,
                    )))
                    links = _ids(ev.get("id"), ev.get("toMessageId"), ev.get("messageId"))
                    in_ledger.append((ev_id, (inp, out), links))
        messages = data.get("messages")
        if isinstance(messages, list):
            for idx, msg in enumerate(messages):
                if not isinstance(msg, dict):
                    continue
                inner = msg.get("message") if isinstance(msg.get("message"), dict) else msg
                role = str(msg.get("role") or inner.get("role") or "").lower()
                if role and role != "assistant":
                    continue
                usage = inner.get("usage") or msg.get("usage")
                with one_record(conn, "amp"):
                    parsed = _parse_amp_usage(usage)
                    if parsed is None:
                        continue
                    inp, cr, cw, out, cost = parsed
                    model = name_of(
                        (usage.get("model") if isinstance(usage, dict) else "")
                        or inner.get("model")
                        or msg.get("model")
                    ).strip() or "unknown"
                    ts_ms = (
                        moment(usage.get("timestamp") if isinstance(usage, dict) else None)
                        or moment(msg.get("timestamp"))
                        or default_ms
                    )
                    ev_id = "amp:%s:m:%s" % (sid, name_of(msg.get("id") or inner.get("id")) or idx)
                    events.append(timed(make_event(
                        ev_id, "amp", sid, "Amp", "anthropic", model, "turn",
                        ts_ms, inp, cr, cw, out, reported_cost=cost,
                    )))
                    ids = _ids(msg.get("id"), inner.get("id"), msg.get("messageId"), inner.get("messageId"))
                    in_messages.append((ev_id, (inp, out), ids))
        if events:
            _store(conn, sid, events, in_messages, in_ledger)
            upsert_sessions(conn, [("amp", sid, title, project)])
            total_events += len(events)
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }
