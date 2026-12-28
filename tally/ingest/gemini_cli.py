"""Gemini CLI ingestor: ~/.gemini/tmp/<project>/chats/session-*.json(l), and the sub-agents in chats/<session>/.

The same reader takes the session files Qwen Code wrote before 0.14 (qwen_code.py reads what it writes now).
Checked against the source of google-gemini/gemini-cli (chatRecordingService.ts).
"""

import json
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (
    BAD_ROW,
    LineScan,
    dedupe_paths,
    env_paths,
    file_signature,
    is_dsbot_temp_dir,
    iso_ms,
    number,
    read_json,
)

_FAMILIES = (
    {
        "id": "gemini_cli",
        "label": "Gemini CLI",
        "default_provider": "google",
        "default_dir": ".gemini",
        "env_vars": ("TALLY_GEMINI_DIR",),
        "home_vars": ("GEMINI_CLI_HOME",),  # stands in for the home folder: its data is in $VAR/.gemini
        "sig_prefix": "gemini_cli_file_v2:",
        "patterns": ("*/chats/session-*.json", "*/chats/session-*.jsonl", "*/chats/*/*.jsonl"),
    },
    {
        "id": "qwen_code",
        "label": "Qwen Code",
        "default_provider": "qwen",
        "default_dir": ".qwen",
        "env_vars": ("TALLY_QWEN_DIR", "QWEN_CODE_HOME", "QWEN_HOME"),
        "home_vars": (),
        "sig_prefix": "qwen_code_file_v2:",
        "patterns": ("*/chats/session-*.json", "*/chats/session-*.jsonl"),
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
        for var in family["home_vars"]:
            raw.extend(p / family["default_dir"] for p in env_paths(var))
        raw.append(HOME / family["default_dir"])
    out = []
    for item in dedupe_paths(raw):
        if item.name == "tmp":
            out.append(item)
        else:
            out.append(item / "tmp")
    return dedupe_paths(out)


SOURCE_META = [
    {
        "id": "gemini_cli",
        "label": "Gemini CLI",
        "paths_fn": lambda: discover_roots(_FAMILIES[0]),
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "checked": "code",
        "partly": "Background calls (compression, checks, summaries) are not written to the session log.",
    }
]


def _load_projects_map(tmp_root):
    """Load optional `<base>/projects.json` hash/slug -> absolute path mapping if present."""
    pfile = tmp_root.parent / "projects.json"
    if not pfile.is_file():
        return {}
    try:
        data = read_json(pfile)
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
    proj_dir = tmp_root / path.relative_to(tmp_root).parts[0]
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
    raw_in, cached, out_raw, thoughts, tool_tok, total = (
        number(tokens.get(k)) for k in ("input", "cached", "output", "thoughts", "tool", "total"))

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


def _jsonl_parts(lines, meta):
    """The messages in the lines added to a session log; what names the session goes into `meta`."""
    for raw in lines:
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if isinstance(obj.get("$set"), dict):
            obj = obj["$set"]  # a checkpoint may carry the whole list again: same ids, counted once
        elif "id" in obj:
            yield obj
            continue
        for key in ("sessionId", "summary", "model", "startTime"):
            if obj.get(key):
                meta[key] = str(obj[key])
        if isinstance(obj.get("messages"), list):
            yield from obj["messages"]


def _call_id(conn, source, path, own, msg_id):
    """The id released Tally gave this call: by the session for a .json file, by the file name for a .jsonl log.

    A conversation moved from the one form to the other keeps the id it has here.
    """
    if path.parent.name != "chats":
        return "%s:%s:%s" % (source, own, msg_id)
    names = (path.stem, own) if path.suffix == ".jsonl" else (own, path.stem)
    ids = ["%s:%s:%s" % (source, name, msg_id) for name in names]
    return next((i for i in ids if conn.execute("SELECT 1 FROM events WHERE id=?", (i,)).fetchone()), ids[0])


def _ingest_family(conn, family, custom_root=None):
    roots = [r for r in discover_roots(family, custom_root=custom_root) if r.is_dir()]
    if not roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    files = []
    projects_maps = {}
    for root in roots:
        projects_maps[root] = _load_projects_map(root)
        try:
            for pattern in family["patterns"]:
                files.extend((root, p) for p in sorted(root.glob(pattern)) if p.is_file())
        except OSError:
            continue

    source = family["id"]
    total_events = 0
    seen_sessions = set()
    for root, path in files:
        meta_key = family["sig_prefix"] + str(path)
        state = meta_json(conn, meta_key)
        meta = dict((state or {}).get("meta") or {})
        try:
            fallback_ms = int(path.stat().st_mtime * 1000)
            if path.suffix == ".jsonl":
                lines = LineScan(path, state or {"offset": 0})
                if not lines.changed:
                    continue
                messages = _jsonl_parts(lines, meta)
            else:
                sig = file_signature(path)
                if state and state.get("sig") == sig:
                    continue
                lines = None
                meta = read_json(path)
                if meta is None:
                    continue
                messages = meta.pop("messages", None) or []
        except (OSError, ValueError, AttributeError, TypeError):
            continue

        project = _project_for_chat_file(path, root, projects_maps[root])
        found = {}
        for idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                continue
            if str(msg.get("type") or msg.get("role") or "").lower() not in ("gemini", "assistant", "model", "qwen"):
                continue
            try:
                split = _split_gemini_tokens(msg.get("tokens") or msg.get("usage"))
            except BAD_ROW:
                continue
            if split is not None:
                found[str(msg.get("id") or idx)] = (msg, split)

        own = str(meta.get("sessionId") or meta.get("id") or path.stem)
        # A sub-agent's file lies in a folder named after the session that started it.
        sid = own if path.parent.name == "chats" else path.parent.name

        if not is_dsbot_temp_dir(project):
            events = []
            for msg_id, (msg, (inp, cr, cw, out)) in found.items():
                events.append(
                    make_event(
                        _call_id(conn, source, path, own, msg_id),
                        source,
                        sid,
                        family["label"],
                        family["default_provider"],
                        str(msg.get("model") or meta.get("model") or "unknown").strip() or "unknown",
                        "turn",
                        iso_ms(msg.get("timestamp")) or iso_ms(meta.get("startTime")) or fallback_ms,
                        inp,
                        cr,
                        cw,
                        out,
                    )
                )
            insert_events(conn, events)
            if events:
                title = "" if sid != own else str(meta.get("summary") or "").strip()  # written by a model
                upsert_sessions(conn, [(source, sid, title, project)])
                total_events += len(events)
                seen_sessions.add(sid)

        kept = {k: meta[k] for k in ("sessionId", "summary", "model", "startTime") if k in meta}
        meta_set_json(conn, meta_key, {**lines.mark, "meta": kept} if lines else {"sig": sig})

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
