"""Kimi Code CLI (`kimi-cli` / `kimi-code`) ingestor: ~/.kimi*/sessions/**/wire.jsonl."""

import json
import re
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import dedupe_paths, env_paths, file_signature, is_dsbot_temp_dir, iso_ms

_TOML_MODEL_RE = re.compile(r'^\s*default_model\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)


def discover_roots(custom_roots=None):
    """Discover Kimi Code CLI `sessions/` roots (~/.kimi-code, ~/.kimi, KIMI_CODE_HOME)."""
    if custom_roots is not None:
        raw = [custom_roots] if isinstance(custom_roots, (str, Path)) else list(custom_roots)
    else:
        raw = []
        for var in ("TALLY_KIMI_DIRS", "KIMI_CODE_HOME"):
            raw.extend(env_paths(var))
        raw.extend([HOME / ".kimi-code", HOME / ".kimi"])
    out = []
    for item in dedupe_paths(raw):
        out.append(item if item.name == "sessions" else (item / "sessions"))
    return dedupe_paths(out)


SOURCE_META = [
    {
        "id": "kimi",
        "label": "Kimi Code",
        "paths_fn": discover_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
    }
]


def _read_default_model(sessions_root):
    """Read optional `default_model` from `<kimi_home>/config.toml` or `kimi.json`."""
    base = sessions_root.parent
    toml_path = base / "config.toml"
    if toml_path.is_file():
        try:
            text = toml_path.read_text(encoding="utf-8", errors="ignore")
            m = _TOML_MODEL_RE.search(text)
            if m:
                return m.group(1).strip()
        except OSError:
            pass
    json_path = base / "kimi.json"
    if json_path.is_file():
        try:
            data = json.loads(json_path.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(data, dict):
                dm = data.get("default_model") or data.get("model")
                if isinstance(dm, str) and dm.strip():
                    return dm.strip()
        except (OSError, ValueError):
            pass
    return ""


def _read_work_dirs(sessions_root):
    """Read optional `<kimi_home>/kimi.json` work_dirs hash/metadata mapping if present."""
    json_path = sessions_root.parent / "kimi.json"
    if not json_path.is_file():
        return {}
    try:
        data = json.loads(json_path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    mapping = {}
    work_dirs = data.get("work_dirs")
    if isinstance(work_dirs, list):
        import hashlib

        for item in work_dirs:
            path = item.get("path") if isinstance(item, dict) else (item if isinstance(item, str) else "")
            if path:
                digest = hashlib.md5(path.encode("utf-8")).hexdigest()
                mapping[digest] = path
    return mapping


def _parse_token_usage(usage):
    if not isinstance(usage, dict):
        return None
    if any(k in usage for k in ("input_other", "input_cache_read", "input_cache_creation")):
        inp = max(0, int(usage.get("input_other") or 0))
        cr = max(0, int(usage.get("input_cache_read") or 0))
        cw = max(0, int(usage.get("input_cache_creation") or 0))
        out = max(0, int(usage.get("output") or usage.get("output_tokens") or 0))
    else:
        raw_in = max(0, int(usage.get("prompt_tokens") or usage.get("input_tokens") or usage.get("input") or 0))
        cr = max(0, int(usage.get("cache_read_input_tokens") or usage.get("cached_tokens") or 0))
        cw = max(0, int(usage.get("cache_creation_input_tokens") or 0))
        out = max(0, int(usage.get("completion_tokens") or usage.get("output_tokens") or usage.get("output") or 0))
        total = max(0, int(usage.get("total_tokens") or 0))
        if cr > 0 and total > 0 and (raw_in + out) == total:
            inp = max(0, raw_in - cr)
        else:
            inp = raw_in
    if not (inp or cr or cw or out):
        return None
    return inp, cr, cw, out


def _read_session_sidecar(wire_path):
    """Inspect sibling or parent metadata.json for title, cwd, and model."""
    for d in (wire_path.parent, wire_path.parent.parent):
        meta_file = d / "metadata.json"
        if meta_file.is_file():
            try:
                obj = json.loads(meta_file.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(obj, dict):
                    return (
                        str(obj.get("title") or obj.get("name") or "").strip(),
                        str(obj.get("work_dir") or obj.get("cwd") or obj.get("directory") or "").strip(),
                        str(obj.get("model") or "").strip(),
                    )
            except (OSError, ValueError):
                pass
    return "", "", ""


def _session_id_from_wire(wire_path, root):
    try:
        rel = wire_path.relative_to(root).parts
    except ValueError:
        rel = wire_path.parts[-3:]
    # Typical layouts:
    #   <work_hash>/<session_id>/wire.jsonl
    #   <work_hash>/<session_id>/agents/<agent_id>/wire.jsonl
    #   <session_id>/wire.jsonl
    if "agents" in rel:
        idx = rel.index("agents")
        if idx >= 1:
            agent_part = rel[idx + 1] if idx + 1 < len(rel) - 1 else ""
            base = rel[idx - 1]
            return ("%s/%s" % (base, agent_part)) if agent_part else base
    if len(rel) >= 2:
        return rel[-2]
    return wire_path.parent.name


def ingest(conn, roots=None):
    """Ingest Kimi Code CLI `wire.jsonl` session streams incrementally by file signature."""
    active_roots = [r for r in discover_roots(custom_roots=roots) if r.is_dir()]
    if not active_roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    wire_files = []
    seen_real = set()
    for root in active_roots:
        try:
            for wf in sorted(root.rglob("wire.jsonl")):
                if not wf.is_file():
                    continue
                try:
                    real = str(wf.resolve())
                except OSError:
                    real = str(wf)
                if real in seen_real:
                    continue
                seen_real.add(real)
                wire_files.append((root, wf))
        except OSError:
            continue

    default_models = {}
    work_dir_maps = {}
    total_events = 0
    seen_sessions = set()

    for root, wf in wire_files:
        try:
            sig = file_signature(wf)
        except OSError:
            continue
        meta_key = "kimi_wire_v1:" + str(wf)
        if meta_json(conn, meta_key) == sig:
            continue

        if root not in default_models:
            default_models[root] = _read_default_model(root)
            work_dir_maps[root] = _read_work_dirs(root)

        title, cwd, sidecar_model = _read_session_sidecar(wf)
        if not cwd:
            try:
                first_part = wf.relative_to(root).parts[0]
                cwd = work_dir_maps[root].get(first_part, "")
            except (ValueError, IndexError):
                pass
        if is_dsbot_temp_dir(cwd):
            meta_set_json(conn, meta_key, sig)
            continue

        sid = _session_id_from_wire(wf, root)
        cur_model = sidecar_model or default_models[root] or "kimi-k2"
        try:
            fallback_ms = int(wf.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0

        events = {}
        try:
            raw_lines = wf.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue

        for idx, line in enumerate(raw_lines):
            if not line.strip():
                continue
            if "token_usage" not in line and "StatusUpdate" not in line and "TurnBegin" not in line and "model" not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue

            msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            mtype = str(msg.get("type") or msg.get("event") or obj.get("type") or obj.get("event") or "")
            payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else (
                obj.get("payload") if isinstance(obj.get("payload"), dict) else msg
            )

            if isinstance(payload.get("model"), str) and payload["model"].strip():
                cur_model = payload["model"].strip()
            elif isinstance(msg.get("model"), str) and msg["model"].strip():
                cur_model = msg["model"].strip()

            usage = payload.get("token_usage") or msg.get("token_usage") or obj.get("token_usage")
            if not isinstance(usage, dict):
                continue
            parsed = _parse_token_usage(usage)
            if parsed is None:
                continue
            inp, cr, cw, out = parsed
            mid = str(
                payload.get("message_id")
                or msg.get("message_id")
                or obj.get("message_id")
                or ("line%d" % idx)
            )
            ts_ms = iso_ms(obj.get("timestamp")) or iso_ms(msg.get("timestamp")) or fallback_ms
            ev_id = "kimi:%s:%s" % (sid, mid)
            events[ev_id] = make_event(
                ev_id,
                "kimi",
                sid,
                "Kimi Code",
                "moonshot",
                cur_model,
                "turn",
                ts_ms,
                inp,
                cr,
                cw,
                out,
            )

        if events:
            conn.execute("DELETE FROM events WHERE source='kimi' AND session=?", (sid,))
            insert_events(conn, events.values())
            upsert_sessions(conn, [("kimi", sid, title, cwd)])
            total_events += len(events)
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(wire_files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }
