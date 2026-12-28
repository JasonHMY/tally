"""GitHub Copilot CLI ingestor: ~/.copilot/session-state/<session-id>/events.jsonl."""

import json
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import dedupe_paths, env_paths, file_signature, is_dsbot_temp_dir, iso_ms


def discover_roots(custom_roots=None):
    """Discover GitHub Copilot CLI `session-state/` directories (~/.copilot/session-state, COPILOT_HOME)."""
    if custom_roots is not None:
        raw = [custom_roots] if isinstance(custom_roots, (str, Path)) else list(custom_roots)
    else:
        raw = []
        for var in ("TALLY_COPILOT_DIRS", "COPILOT_HOME"):
            raw.extend(env_paths(var))
        raw.append(HOME / ".copilot")
    out = []
    for item in dedupe_paths(raw):
        out.append(item if item.name == "session-state" else (item / "session-state"))
    return dedupe_paths(out)


SOURCE_META = [
    {
        "id": "copilot",
        "label": "Copilot CLI",
        "paths_fn": discover_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
    }
]


def _read_workspace_yaml(sess_dir):
    """Parse simple scalar `cwd:` and `summary:` keys from optional workspace.yaml without PyYAML."""
    wf = sess_dir / "workspace.yaml"
    if not wf.is_file():
        return "", ""
    cwd, title = "", ""
    try:
        for line in wf.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            key, val = stripped.split(":", 1)
            key = key.strip().lower()
            val = val.strip().strip('"').strip("'").strip()
            if not val:
                continue
            if key in ("cwd", "working_directory", "workspace") and not cwd:
                cwd = val
            elif key in ("summary", "title", "name") and not title:
                title = val
    except OSError:
        pass
    return title, cwd


def _parse_usage_dict(u):
    if not isinstance(u, dict):
        return None
    raw_in = max(0, int(u.get("inputTokens") or u.get("input_tokens") or u.get("promptTokens") or 0))
    out = max(0, int(u.get("outputTokens") or u.get("output_tokens") or u.get("completionTokens") or 0))
    cr = max(0, int(u.get("cacheReadTokens") or u.get("cache_read_input_tokens") or u.get("cachedTokens") or 0))
    cw = max(0, int(u.get("cacheWriteTokens") or u.get("cache_creation_input_tokens") or 0))
    total = max(0, int(u.get("totalTokens") or u.get("total_tokens") or 0))
    if (cr or cw) and total > 0 and (raw_in + out) == total:
        inp = max(0, raw_in - cr - cw)
    elif cr > 0 and raw_in >= cr and total == 0:
        # Copilot CLI assistant.usage inputTokens typically bundles cacheReadTokens
        inp = max(0, raw_in - cr)
    else:
        inp = raw_in
    cost = None
    if u.get("cost") is not None:
        try:
            cv = float(u["cost"])
            if cv > 0:
                cost = cv
        except (TypeError, ValueError):
            pass
    if not (inp or out or cr or cw):
        return None
    return inp, cr, cw, out, cost


def ingest(conn, roots=None):
    """Ingest GitHub Copilot CLI `events.jsonl` files incrementally by file signature."""
    active_roots = [r for r in discover_roots(custom_roots=roots) if r.is_dir()]
    if not active_roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    files = []
    seen_real = set()
    for root in active_roots:
        try:
            for ef in sorted(root.glob("*/events.jsonl")):
                if not ef.is_file():
                    continue
                try:
                    real = str(ef.resolve())
                except OSError:
                    real = str(ef)
                if real in seen_real:
                    continue
                seen_real.add(real)
                files.append(ef)
        except OSError:
            continue

    total_events = 0
    seen_sessions = set()
    for ef in files:
        sess_dir = ef.parent
        try:
            sig = file_signature(ef)
            wy = sess_dir / "workspace.yaml"
            if wy.is_file():
                sig.extend(file_signature(wy))
        except OSError:
            continue
        meta_key = "copilot_file_v1:" + str(ef)
        if meta_json(conn, meta_key) == sig:
            continue

        sid = sess_dir.name
        title, cwd = _read_workspace_yaml(sess_dir)
        try:
            fallback_ms = int(ef.stat().st_mtime * 1000)
            lines = ef.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue

        cur_model = ""
        turn_events = []
        shutdown_events = []
        for idx, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            etype = str(obj.get("type") or "")
            data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
            ts_ms = iso_ms(obj.get("timestamp")) or fallback_ms

            if etype == "session.start":
                ctx = data.get("context") if isinstance(data.get("context"), dict) else {}
                cwd = str(data.get("cwd") or ctx.get("cwd") or cwd).strip()
                cur_model = str(data.get("model") or cur_model).strip()
            elif etype == "session.model_change":
                cur_model = str(data.get("newModel") or data.get("model") or cur_model).strip()
            elif etype == "assistant.usage":
                u_obj = data.get("usage") if isinstance(data.get("usage"), dict) else data
                parsed = _parse_usage_dict(u_obj)
                if parsed is None:
                    continue
                inp, cr, cw, out, cost = parsed
                model = str(data.get("model") or u_obj.get("model") or cur_model or "unknown").strip() or "unknown"
                ev_id = "copilot:%s:%s" % (sid, str(obj.get("id") or data.get("interactionId") or idx))
                turn_events.append(
                    make_event(
                        ev_id, "copilot", sid, "Copilot CLI", "openai", model, "turn",
                        ts_ms, inp, cr, cw, out, reported_cost=cost,
                    )
                )
            elif etype == "session.shutdown":
                mm = data.get("modelMetrics")
                if isinstance(mm, dict):
                    for m_name, m_val in mm.items():
                        if not isinstance(m_val, dict):
                            continue
                        u_obj = m_val.get("usage") if isinstance(m_val.get("usage"), dict) else m_val
                        parsed = _parse_usage_dict(u_obj)
                        if parsed is None:
                            continue
                        inp, cr, cw, out, cost = parsed
                        shutdown_events.append(
                            make_event(
                                "copilot:%s:shutdown:%s" % (sid, m_name),
                                "copilot", sid, "Copilot CLI", "openai", str(m_name),
                                "session", ts_ms, inp, cr, cw, out, reported_cost=cost,
                            )
                        )

        if is_dsbot_temp_dir(cwd):
            meta_set_json(conn, meta_key, sig)
            continue

        events = turn_events or shutdown_events
        if events:
            conn.execute("DELETE FROM events WHERE source='copilot' AND session=?", (sid,))
            insert_events(conn, events)
            upsert_sessions(conn, [("copilot", sid, title, cwd)])
            total_events += len(events)
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }
