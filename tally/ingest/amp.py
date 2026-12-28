"""Amp (`ampcode`) ingestor: ~/.local/share/amp/threads/*.json (usageLedger + messages fallback)."""

import json
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import dedupe_paths, env_paths, file_signature, iso_ms, platform_data_candidates, xdg_config_home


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
    inp = max(0, int(obj.get("inputTokens") or obj.get("input_tokens") or 0))
    out = max(0, int(obj.get("outputTokens") or obj.get("output_tokens") or 0))
    cw = max(0, int(obj.get("cacheCreationInputTokens") or obj.get("cache_creation_input_tokens") or 0))
    cr = max(0, int(obj.get("cacheReadInputTokens") or obj.get("cache_read_input_tokens") or 0))
    total = max(0, int(obj.get("totalTokens") or obj.get("total_tokens") or 0))
    if (cr or cw) and total > 0 and (inp + out) == total:
        inp = max(0, inp - cr - cw)
    cost = None
    for ck in ("costUsd", "cost_usd", "cost"):
        if obj.get(ck) is not None:
            try:
                cv = float(obj[ck])
                if cv > 0:
                    cost = cv
                    break
            except (TypeError, ValueError):
                pass
    if not (inp or out or cw or cr or cost is not None):
        return None
    return inp, cr, cw, out, cost


def _extract_project(data):
    for key in ("cwd", "workspacePath", "workingDirectory"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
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

                    return parse_file_uri(first["uri"])
    return ""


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
        meta_key = "amp_thread_v1:" + str(path)
        if meta_json(conn, meta_key) == sig:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            meta_set_json(conn, meta_key, sig)
            continue

        sid = str(data.get("id") or path.stem)
        title = str(data.get("title") or "").strip()
        project = _extract_project(data)
        try:
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0
        default_ms = iso_ms(data.get("created") or data.get("createdAt") or data.get("updatedAt")) or fallback_ms

        events = []
        ledger = data.get("usageLedger")
        ledger_events = ledger.get("events") if isinstance(ledger, dict) else None
        if isinstance(ledger_events, list) and ledger_events:
            for idx, ev in enumerate(ledger_events):
                if not isinstance(ev, dict):
                    continue
                parsed = _parse_amp_usage(ev)
                if parsed is None:
                    continue
                inp, cr, cw, out, cost = parsed
                model = str(ev.get("model") or "unknown").strip() or "unknown"
                ts_ms = iso_ms(ev.get("timestamp")) or default_ms
                ev_id = "amp:%s:l:%s" % (sid, str(ev.get("id") or idx))
                events.append(
                    make_event(
                        ev_id, "amp", sid, "Amp", "anthropic", model, "turn",
                        ts_ms, inp, cr, cw, out, reported_cost=cost,
                    )
                )
        else:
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
                    parsed = _parse_amp_usage(usage)
                    if parsed is None:
                        continue
                    inp, cr, cw, out, cost = parsed
                    model = str(
                        (usage.get("model") if isinstance(usage, dict) else "")
                        or inner.get("model")
                        or msg.get("model")
                        or "unknown"
                    ).strip() or "unknown"
                    ts_ms = (
                        iso_ms(usage.get("timestamp") if isinstance(usage, dict) else None)
                        or iso_ms(msg.get("timestamp"))
                        or default_ms
                    )
                    ev_id = "amp:%s:m:%s" % (sid, str(msg.get("id") or inner.get("id") or idx))
                    events.append(
                        make_event(
                            ev_id, "amp", sid, "Amp", "anthropic", model, "turn",
                            ts_ms, inp, cr, cw, out, reported_cost=cost,
                        )
                    )

        if events:
            conn.execute("DELETE FROM events WHERE source='amp' AND session=?", (sid,))
            insert_events(conn, events)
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
