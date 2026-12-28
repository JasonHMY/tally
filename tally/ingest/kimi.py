"""Kimi Code ingestor: ~/.kimi*/sessions/**/wire.jsonl.

`kimi-code` writes one `usage.record` per model request (checked against the source of MoonshotAI/kimi-code 2.11);
its scope (turn, session, prediction) only says what the request was for, so all of them count. The older
`kimi-cli` wrote `token_usage` in its status updates.
"""

import json
import re
from pathlib import Path

from ..config import HOME
from ..db import insert_events, insert_new_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (
    BAD_ROW,
    LineScan,
    dedupe_paths,
    env_paths,
    file_signature,
    is_dsbot_temp_dir,
    iso_ms,
    number,
)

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
        "checked": "code",
        "partly": "Calls whose tokens Kimi Code only estimated are left out.",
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
        inp = number(usage.get("input_other"))
        cr = number(usage.get("input_cache_read"))
        cw = number(usage.get("input_cache_creation"))
        out = number(usage.get("output") or usage.get("output_tokens"))
    else:
        raw_in = number(usage.get("prompt_tokens") or usage.get("input_tokens") or usage.get("input"))
        cr = number(usage.get("cache_read_input_tokens") or usage.get("cached_tokens"))
        cw = number(usage.get("cache_creation_input_tokens"))
        out = number(usage.get("completion_tokens") or usage.get("output_tokens") or usage.get("output"))
        total = number(usage.get("total_tokens"))
        if total > 0 and (raw_in + out) == total and cr + cw <= raw_in:
            inp = raw_in - cr - cw  # the declared total shows both cache parts are inside the input
        else:
            inp = raw_in
    if not (inp or cr or cw or out):
        return None
    return inp, cr, cw, out


def _read_session_sidecar(wire_path):
    """Inspect sibling or parent metadata.json for cwd and model. Its title may be the first message: not taken."""
    for d in (wire_path.parent, wire_path.parent.parent):
        meta_file = d / "metadata.json"
        if meta_file.is_file():
            try:
                obj = json.loads(meta_file.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(obj, dict):
                    return (
                        str(obj.get("work_dir") or obj.get("cwd") or obj.get("directory") or "").strip(),
                        str(obj.get("model") or "").strip(),
                    )
            except (OSError, ValueError):
                pass
    return "", ""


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


def _read_json(path):
    try:
        obj = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _code_session(wire_path):
    """(session folder, agent) for `<session>/agents/<agent>/wire.jsonl`."""
    if wire_path.parent.parent.name == "agents":
        return wire_path.parents[2], wire_path.parent.name
    return wire_path.parent, "main"


def _indexed_cwd(root, sid):
    try:
        with open(root.parent / "session_index.jsonl", encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                if sid in line:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("sessionId") == sid:
                        return str(row.get("workDir") or "")
    except OSError:
        pass
    return ""


def _code_model(alias, models):
    """(provider, model) behind the name `usage.record` uses."""
    if alias in models:
        return models[alias]
    if alias.startswith("kimi-code/"):
        return "moonshot", alias[len("kimi-code/"):]
    return (alias.split("/", 1)[0] if "/" in alias else "unknown"), alias or "unknown"


def _ancestors(session_dir):
    """The sessions a fork came from, the oldest first: each `state.json` names the one before."""
    chain, seen, current = [], {session_dir.name}, session_dir
    while True:
        parent = str(_read_json(current / "state.json").get("forkedFrom") or "")
        if not parent or parent in seen or "/" in parent or "\\" in parent:
            return chain[::-1]
        chain.append(parent)
        seen.add(parent)
        current = session_dir.parent / parent


def _call_event(sid, agent, call):
    ms, inp, cr, cw, out, provider, model = call
    event_id = "kimi:code:%s:%s:%d:%d.%d.%d.%d" % (sid, agent, ms, inp, cr, cw, out)
    return event_id, make_event(event_id, "kimi", sid, "Kimi Code", provider, model, "turn", ms, inp, cr, cw, out)


def _ingest_code(conn, root, wire_path):
    """Read the `usage.record` lines added to one wire log. Returns (events, session) or None for an older log."""
    key = "kimi_code_v1:" + str(wire_path)
    state = meta_json(conn, key) or {"offset": 0}
    session_dir, agent_id = _code_session(wire_path)
    info_path = session_dir / "state.json"
    try:
        lines = LineScan(wire_path, state)
        named = info_path.stat().st_mtime_ns if info_path.is_file() else 0
    except OSError:
        return None
    sid = session_dir.name
    code = bool(state.get("code"))
    if not lines.changed and named == state.get("named"):
        return ([], sid) if code else None

    models = dict(state.get("models") or {})
    own, copied = [], []  # calls; and for each fork marker the calls above it
    for raw in lines:
        if b'"usage.record"' not in raw and b'"llm.request"' not in raw and b'"forked"' not in raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        kind = obj.get("type")
        if kind == "forked":
            # Everything above this line was copied from the session it was forked from.
            copied.append(own)
            own = []
        elif kind == "llm.request" and obj.get("modelAlias") and obj.get("model"):
            provider = str(obj.get("provider") or "unknown")
            models[str(obj["modelAlias"])] = ["moonshot" if provider == "kimi" else provider, str(obj["model"])]
        elif kind == "usage.record" and isinstance(obj.get("usage"), dict):
            code = True
            usage = obj["usage"]
            if usage.get("source") in ("estimated", "partial"):
                continue
            try:
                inp, cr, cw, out = (
                    number(usage.get(k)) for k in ("inputOther", "inputCacheRead", "inputCacheCreation", "output"))
                ms = iso_ms(obj.get("time"))
            except BAD_ROW:
                continue
            if not ms or not (inp or cr or cw or out):
                continue
            provider, model = _code_model(str(obj.get("model") or ""), models)
            own.append((str(obj.get("agentId") or agent_id), (ms, inp, cr, cw, out, provider, model)))

    info = _read_json(info_path)
    cwd = str(info.get("cwd") or info.get("workDir") or "") or (_indexed_cwd(root, sid) if code else "")
    # Only a title somebody typed: a generated one may be the first message, and a fork or an undo repeats it.
    title = info.get("title") if info.get("titleKind") == "custom" else (
        None if info.get("titleKind") else info.get("customTitle"))
    title = str(title or "").strip()
    if title.startswith(("Fork: ", "Undo: ")):
        title = ""
    if is_dsbot_temp_dir(cwd):
        own, copied = [], []
    # What a fork copied is the call of the session it was copied from, whichever of the two is read first.
    chain = _ancestors(session_dir) if copied else []
    copies = {}
    for n, calls in enumerate(copied):
        source_sid = chain[max(0, len(chain) - len(copied) + n)] if chain else sid
        copies.update(_call_event(source_sid, agent, call) for agent, call in calls)
    if copied and not chain:  # where it came from is not said: a call any session has is that call
        copies = {i: row for i, row in copies.items() if not conn.execute(
            "SELECT 1 FROM events WHERE id LIKE ? AND calls<>0", ("kimi:code:%:" + i.split(":", 3)[3],)).fetchone()}
    own = dict(_call_event(sid, agent, call) for agent, call in own)
    insert_events(conn, own.values())
    insert_new_events(conn, copies.values())
    if code and (own or copies or title):
        upsert_sessions(conn, [("kimi", sid, title, cwd)])
    meta_set_json(conn, key, {**lines.mark, "code": code, "named": named, "models": models})
    return (list(own) + list(copies), sid) if code else None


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
        current = _ingest_code(conn, root, wf)
        if current is not None:
            if current[0]:
                total_events += len(current[0])
                seen_sessions.add(current[1])
            continue
        try:
            sig = file_signature(wf)
        except OSError:
            continue
        meta_key = "kimi_wire_v2:" + str(wf)
        state = meta_json(conn, meta_key) or {}
        if state.get("sig") == sig:
            continue

        if root not in default_models:
            default_models[root] = _read_default_model(root)
            work_dir_maps[root] = _read_work_dirs(root)

        cwd, sidecar_model = _read_session_sidecar(wf)
        if not cwd:
            try:
                first_part = wf.relative_to(root).parts[0]
                cwd = work_dir_maps[root].get(first_part, "")
            except (ValueError, IndexError):
                pass
        if is_dsbot_temp_dir(cwd):
            meta_set_json(conn, meta_key, {"sig": sig})
            continue

        sid = _session_id_from_wire(wf, root)
        cur_model = sidecar_model or default_models[root] or "kimi-k2"
        try:
            fallback_ms = int(wf.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0

        events = {}
        try:
            handle = open(wf, encoding="utf-8", errors="ignore")
        except OSError:
            continue

        for idx, line in enumerate(handle):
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
            try:
                parsed = _parse_token_usage(usage)
            except BAD_ROW:
                continue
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

        handle.close()
        # Only what this file said before is taken back: a session may be spread over several files.
        # A call that is no longer in the file stays counted, unless the file shows it under another id.
        shown = {(e[9], e[10], e[11], e[12], e[14]) for i, e in events.items() if i not in (state.get("ids") or ())}
        gone = [i for i in set(state.get("ids") or ()) - set(events) if tuple(conn.execute(
            "SELECT time, input, cache_read, cache_write, output FROM events WHERE id=?", (i,)).fetchone() or ())
            in shown]
        conn.executemany("DELETE FROM events WHERE id=?", [(i,) for i in gone])
        if events:
            insert_events(conn, events.values())
            upsert_sessions(conn, [("kimi", sid, "", cwd)])
            total_events += len(events)
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, {"sig": sig, "ids": sorted((set(state.get("ids") or ()) - set(gone)) | set(events))})

    return {
        "files": len(wire_files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }
