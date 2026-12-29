"""Cursor & GrokBot ingestor via T3 Code's local account usage cache (read-only)."""

import hashlib
import json
import os
from pathlib import Path

from ..config import HOME
from ..db import amount, insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import dedupe_paths, env_paths, file_signature, name_of, one_record, timed, token_count, whole

CURSOR_CACHE_PATH = HOME / ".t3/userdata/usage-cursor-account-cache-v2.json"


def _candidate_caches():
    out = []
    env_c = (os.environ.get("TALLY_CURSOR_CACHE") or "").strip()
    if env_c:
        out.append(Path(env_c).expanduser())
    for t3 in env_paths("T3_USERDATA_DIR"):
        out.append(t3 / "usage-cursor-account-cache-v2.json")
    out.append(CURSOR_CACHE_PATH)
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        out.append(Path(appdata).expanduser() / "t3/userdata/usage-cursor-account-cache-v2.json")
    return dedupe_paths(out)


def _resolve_cache(cache_path=None):
    if cache_path is not None:
        p = Path(cache_path).expanduser()
        return p if p.is_file() else None
    for cand in _candidate_caches():
        if cand.is_file():
            return cand
    return None


SOURCE_META = [
    {
        "id": "cursor",
        "label": "Cursor",
        "paths_fn": _candidate_caches,
        "missing": "未检测到 T3 本地 Cursor 缓存",
        "missing_en": "Local T3 Cursor cache not found",
        "detail_suffix": "经 T3 Code 本地缓存同步",
        "detail_suffix_en": "Synced via T3 Code local cache",
    },
    {
        "id": "grokbot",
        "label": "GrokBot",
        "paths_fn": _candidate_caches,
        "missing": "未检测到 T3 本地 GrokBot 缓存",
        "missing_en": "Local T3 GrokBot cache not found",
        "detail_suffix": "经 T3 Code 本地缓存同步",
        "detail_suffix_en": "Synced via T3 Code local cache",
    },
]


def _classify_record(raw_model):
    low = (raw_model or "").strip().lower()
    if low.startswith("grok-bot"):
        return "grokbot", "GrokBot", "xai"
    return "cursor", "Cursor", "cursor"


def _session_title(sess_id):
    if not sess_id:
        return ""
    if sess_id.startswith("sand-subagent-"):
        return "Subagent " + sess_id[len("sand-subagent-"):][:8]
    if sess_id.startswith("dream-"):
        return "Dream " + sess_id[len("dream-"):][:8]
    return sess_id[:12]


def ingest(conn, cache_path=None):
    """Ingest Cursor & GrokBot records from T3 Code's local JSON cache incrementally by file sig."""
    target = _resolve_cache(cache_path)
    if not target:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    try:
        sig = file_signature(target)
    except OSError:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    if meta_json(conn, "cursor_cache_sig_v1") == sig:
        return {"files": 1, "events": 0, "sessions": 0, "excluded": 0}

    try:
        data = json.loads(target.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0, "error": True}

    if not isinstance(data, dict):
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    strings = data.get("strings")
    accounts = data.get("accounts")
    if not isinstance(strings, list) or not isinstance(accounts, dict):
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    # The cache only holds recent calls. What it no longer holds was still spent, so nothing is dropped here.
    batch = []
    sessions = {}
    total_events = 0
    s_len = len(strings)
    twins = {}

    for acc_val in accounts.values():
        if not isinstance(acc_val, dict):
            continue
        records = acc_val.get("records")
        if not isinstance(records, list):
            continue
        for idx, rec in enumerate(records):
            if not isinstance(rec, list) or len(rec) < 8:
                continue
            with one_record(conn, "cursor"):  # all of it is read before anything is remembered for it
                ts_ms = whole(rec[0])
                inp, cr, cw, out = (token_count(n) for n in rec[3:7])
                m_idx = rec[1]
                s_idx = rec[2]
                raw_model = name_of(
                    strings[m_idx] if isinstance(m_idx, int) and 0 <= m_idx < s_len else m_idx or "unknown")
                sess_id = name_of(
                    strings[s_idx] if isinstance(s_idx, int) and 0 <= s_idx < s_len else s_idx or "default")
                cost_usd = amount(rec[7])  # a price that is none is no price, and the call stays
                if not (inp or cr or cw or out or (cost_usd and cost_usd > 0)):
                    continue

                source, agent, fallback_prov = _classify_record(raw_model)
                if len(rec) > 8 and rec[8]:  # every call T3 Code keeps today has one
                    ev_id = name_of(rec[8])
                else:
                    ev_id = "%s:%d:%s:%s:%d:%d:%d:%d" % (source, ts_ms, sess_id, raw_model, inp, cr, cw, out)
                    if len(ev_id) > 250:
                        ev_id = "%s:%d:%s" % (source, ts_ms, hashlib.blake2b(ev_id.encode(), digest_size=16).hexdigest())
                    twins[ev_id] = twins.get(ev_id, 0) + 1
                    if twins[ev_id] > 1:
                        ev_id += ":%d" % twins[ev_id]

                batch.append(
                    timed(make_event(
                        ev_id,
                        source,
                        sess_id,
                        agent,
                        fallback_prov,
                        raw_model,
                        "turn",
                        ts_ms,
                        inp,
                        cr,
                        cw,
                        out,
                        cache_write_1h=0,
                        reported_cost=cost_usd,
                    ))
                )
                sessions.setdefault((source, sess_id), _session_title(sess_id))
                total_events += 1
            if len(batch) >= 5000:
                insert_events(conn, batch)
                batch = []

    insert_events(conn, batch)
    upsert_sessions(conn, [(src, sid, title, "") for (src, sid), title in sessions.items()])
    meta_set_json(conn, "cursor_cache_sig_v1", sig)
    return {
        "files": 1,
        "events": total_events,
        "sessions": len(sessions),
        "excluded": 0,
    }
