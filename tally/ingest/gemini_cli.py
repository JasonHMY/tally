"""Gemini CLI & Qwen Code ingestor: ~/.{gemini,qwen}/tmp/<project>/chats/session-*.json(l)."""

import json
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import dedupe_paths, env_paths, file_signature, is_dsbot_temp_dir, iso_ms

_FAMILIES = (
    {
        "id": "gemini_cli",
        "label": "Gemini CLI",
        "default_provider": "google",
        "default_dir": ".gemini",
        "env_vars": ("TALLY_GEMINI_DIR", "GEMINI_CLI_HOME"),
        "sig_prefix": "gemini_cli_file_v1:",
    },
    {
        "id": "qwen_code",
        "label": "Qwen Code",
        "default_provider": "qwen",
        "default_dir": ".qwen",
        "env_vars": ("TALLY_QWEN_DIR", "QWEN_CODE_HOME"),
        "sig_prefix": "qwen_code_file_v1:",
    },
)


def discover_roots(family, custom_root=None):
    """Return candidate `<home>/tmp` directories for Gemini CLI or Qwen Code."""
    if custom_root is not None:
        raw = [custom_root] if isinstance(custom_root, (str, Path)) else list(custom_root)
    else:
        raw = []
        for var in family["env_vars"]:
            raw.extend(env_paths(var))
        raw.append(HOME / family["default_dir"])
    out = []
    for item in dedupe_paths(raw):
        if item.name == "tmp":
            out.append(item)
        else:
            out.append(item / "tmp")
    return dedupe_paths(out)


def _source_meta():
    items = []
    for fam in _FAMILIES:
        items.append({
            "id": fam["id"],
            "label": fam["label"],
            "paths_fn": (lambda f=fam: discover_roots(f)),
            "missing": "无本地会话日志",
            "missing_en": "No local session logs found",
        })
    return items


SOURCE_META = _source_meta()


def _load_projects_map(tmp_root):
    """Load optional `<base>/projects.json` hash/slug -> absolute path mapping if present."""
    pfile = tmp_root.parent / "projects.json"
    if not pfile.is_file():
        return {}
    try:
        data = json.loads(pfile.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    mapping = {}
    projects = data.get("projects") if isinstance(data.get("projects"), dict) else data
    for k, v in projects.items():
        if isinstance(v, str) and v:
            # projects.json in Gemini CLI maps path -> slug or slug -> path across versions
            if "/" in k or "\\" in k:
                mapping[v] = k
            else:
                mapping[k] = v
    return mapping


def _project_for_chat_file(path, tmp_root, projects_map):
    proj_dir = path.parent.parent
    marker = proj_dir / ".project_root"
    if marker.is_file():
        try:
            text = marker.read_text(encoding="utf-8", errors="ignore").strip()
            if text:
                return text
        except OSError:
            pass
    key = proj_dir.name
    if key in projects_map:
        return projects_map[key]
    return ""


def _split_gemini_tokens(tokens):
    """Split Gemini CLI `tokens` dict into mutually exclusive (input, cache_read, cache_write, output)."""
    if not isinstance(tokens, dict):
        return None
    raw_in = max(0, int(tokens.get("input") or 0))
    cached = max(0, int(tokens.get("cached") or 0))
    out_raw = max(0, int(tokens.get("output") or 0))
    thoughts = max(0, int(tokens.get("thoughts") or 0))
    tool_tok = max(0, int(tokens.get("tool") or 0))
    total = max(0, int(tokens.get("total") or 0))

    # Determine whether `cached` is already included inside `input` (standard Gemini API behavior).
    if total > 0 and (raw_in + cached + out_raw + thoughts + tool_tok) == total:
        fresh_in = raw_in
    else:
        fresh_in = max(0, raw_in - cached)

    inp = fresh_in + tool_tok
    out = out_raw + thoughts
    if not (inp or cached or out):
        return None
    return inp, cached, 0, out


def _read_session_payload(path):
    """Parse either a single session JSON file or a JSONL session transcript."""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None, []
    stripped = text.strip()
    if not stripped:
        return None, []
    if path.suffix.lower() == ".jsonl":
        meta = {}
        msgs = []
        for line in stripped.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if "messages" in obj and isinstance(obj["messages"], list):
                meta.update(obj)
                msgs.extend(obj["messages"])
            else:
                msgs.append(obj)
        return meta, msgs
    try:
        obj = json.loads(stripped)
    except ValueError:
        return None, []
    if not isinstance(obj, dict):
        return None, []
    msgs = obj.get("messages")
    return obj, msgs if isinstance(msgs, list) else []


def _ingest_family(conn, family, custom_root=None):
    roots = [r for r in discover_roots(family, custom_root=custom_root) if r.is_dir()]
    if not roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    files = []
    projects_maps = {}
    for root in roots:
        projects_maps[root] = _load_projects_map(root)
        try:
            for pattern in ("*/chats/session-*.json", "*/chats/session-*.jsonl"):
                for p in sorted(root.glob(pattern)):
                    if p.is_file():
                        files.append((root, p))
        except OSError:
            continue

    source = family["id"]
    agent = family["label"]
    default_prov = family["default_provider"]
    sig_prefix = family["sig_prefix"]

    total_events = 0
    seen_sessions = set()
    for root, path in files:
        try:
            sig = file_signature(path)
        except OSError:
            continue
        meta_key = sig_prefix + str(path)
        if meta_json(conn, meta_key) == sig:
            continue

        meta, messages = _read_session_payload(path)
        if meta is None:
            continue

        project = _project_for_chat_file(path, root, projects_maps[root])
        if is_dsbot_temp_dir(project):
            meta_set_json(conn, meta_key, sig)
            continue

        sid = str(meta.get("sessionId") or meta.get("id") or path.stem)
        title = str(meta.get("summary") or meta.get("title") or "").strip()
        try:
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            fallback_ms = 0

        events = []
        for idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                continue
            mtype = str(msg.get("type") or msg.get("role") or "").lower()
            if mtype not in ("gemini", "assistant", "model", "qwen"):
                continue
            split = _split_gemini_tokens(msg.get("tokens") or msg.get("usage"))
            if split is None:
                continue
            inp, cr, cw, out = split
            model = str(msg.get("model") or meta.get("model") or "unknown").strip() or "unknown"
            msg_id = str(msg.get("id") or idx)
            ts_ms = iso_ms(msg.get("timestamp")) or iso_ms(meta.get("startTime")) or fallback_ms
            events.append(
                make_event(
                    "%s:%s:%s" % (source, sid, msg_id),
                    source,
                    sid,
                    agent,
                    default_prov,
                    model,
                    "turn",
                    ts_ms,
                    inp,
                    cr,
                    cw,
                    out,
                )
            )

        if events:
            conn.execute("DELETE FROM events WHERE source=? AND session=?", (source, sid))
            insert_events(conn, events)
            upsert_sessions(conn, [(source, sid, title, project)])
            total_events += len(events)
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }


def ingest(conn, gemini_root=None, qwen_root=None):
    """Ingest Gemini CLI and Qwen Code session logs incrementally."""
    res_g = _ingest_family(conn, _FAMILIES[0], custom_root=gemini_root)
    res_q = _ingest_family(conn, _FAMILIES[1], custom_root=qwen_root)
    return {
        "files": res_g["files"] + res_q["files"],
        "events": res_g["events"] + res_q["events"],
        "sessions": res_g["sessions"] + res_q["sessions"],
        "excluded": res_g["excluded"] + res_q["excluded"],
    }
