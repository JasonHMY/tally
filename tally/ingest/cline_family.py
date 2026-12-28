"""Cline / Roo Code / Kilo Code ingestor: VS Code globalStorage tasks/*/ui_messages.json."""

import json
import re
from pathlib import Path

from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import dedupe_paths, env_paths, file_signature, iso_ms, vscode_global_storage_dirs

_EXTENSIONS = (
    {
        "id": "cline",
        "label": "Cline",
        "ext_id": "saoudrizwan.claude-dev",
        "env_var": "TALLY_CLINE_DIRS",
        "sig_prefix": "cline_task_v1:",
    },
    {
        "id": "roo_code",
        "label": "Roo Code",
        "ext_id": "rooveterinaryinc.roo-cline",
        "env_var": "TALLY_ROO_DIRS",
        "sig_prefix": "roo_code_task_v1:",
    },
    {
        "id": "kilo_code",
        "label": "Kilo Code",
        "ext_id": "kilocode.kilo-code",
        "env_var": "TALLY_KILO_DIRS",
        "sig_prefix": "kilo_code_task_v1:",
    },
)

_CWD_TAG_RE = re.compile(r"Current Working Directory \(([^)\r\n]+)\)")


def discover_tasks_dirs(ext_cfg, custom_dirs=None):
    """Discover `tasks/` roots for a Cline-family extension across installed VS Code forks."""
    if custom_dirs is not None:
        raw = [custom_dirs] if isinstance(custom_dirs, (str, Path)) else list(custom_dirs)
        out = []
        for item in dedupe_paths(raw):
            out.append(item if item.name == "tasks" else (item / "tasks" if (item / "tasks").is_dir() else item))
        return dedupe_paths(out)

    candidates = []
    for p in env_paths(ext_cfg["env_var"]):
        candidates.append(p if p.name == "tasks" else (p / "tasks" if (p / "tasks").is_dir() else p))
    for gs in vscode_global_storage_dirs():
        candidates.append(gs / ext_cfg["ext_id"] / "tasks")
    return dedupe_paths(candidates)


SOURCE_META = [
    {
        "id": cfg["id"],
        "label": cfg["label"],
        "paths_fn": (lambda c=cfg: discover_tasks_dirs(c)),
        "missing": "无本地扩展任务记录",
        "missing_en": "No local extension task logs found",
    }
    for cfg in _EXTENSIONS
]


def _load_task_metadata(task_dir):
    """Read optional `task_metadata.json` for model usage hints."""
    meta_file = task_dir / "task_metadata.json"
    if not meta_file.is_file():
        return "", ""
    try:
        data = json.loads(meta_file.read_text(encoding="utf-8", errors="ignore"))
    except (OSError, ValueError):
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    model_id = ""
    provider = ""
    usage_list = data.get("model_usage")
    if isinstance(usage_list, list):
        for item in reversed(usage_list):
            if isinstance(item, dict) and (item.get("model_id") or item.get("modelId")):
                model_id = str(item.get("model_id") or item.get("modelId")).strip()
                provider = str(item.get("model_provider_id") or item.get("provider") or "").strip().lower()
                break
    return model_id, provider


def _parse_api_req_metrics(entry):
    """Extract (in, cache_read, cache_write, out, cost, model, provider, request_text) or None."""
    payload = {}
    raw_text = entry.get("text")
    if isinstance(raw_text, str) and raw_text.lstrip().startswith("{"):
        try:
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = {}

    def _pick(*keys):
        for k in keys:
            if k in payload and payload[k] is not None:
                return payload[k]
            if k in entry and entry[k] is not None:
                return entry[k]
        return None

    try:
        raw_in = max(0, int(_pick("tokensIn", "inputTokens") or 0))
        out = max(0, int(_pick("tokensOut", "outputTokens") or 0))
        cw = max(0, int(_pick("cacheWrites", "cacheWriteTokens") or 0))
        cr = max(0, int(_pick("cacheReads", "cacheReadTokens") or 0))
    except (TypeError, ValueError):
        return None

    raw_cost = _pick("cost")
    cost = None
    if raw_cost is not None:
        try:
            cval = float(raw_cost)
            if cval > 0:
                cost = cval
        except (TypeError, ValueError):
            cost = None

    if not (raw_in or out or cw or cr or cost is not None):
        return None

    model = str(_pick("modelId", "model", "apiModelId") or "").strip()
    provider = str(_pick("apiProvider", "provider", "apiProtocol") or "").strip().lower()
    req_text = payload.get("request") if isinstance(payload.get("request"), str) else ""
    return raw_in, cr, cw, out, cost, model, provider, req_text


def _ingest_extension(conn, ext_cfg, custom_dirs=None):
    roots = [r for r in discover_tasks_dirs(ext_cfg, custom_dirs=custom_dirs) if r.is_dir()]
    if not roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    task_files = []
    seen_real = set()
    for root in roots:
        try:
            for ui_file in sorted(root.glob("*/ui_messages.json")):
                if not ui_file.is_file():
                    continue
                try:
                    real = str(ui_file.resolve())
                except OSError:
                    real = str(ui_file)
                if real in seen_real:
                    continue
                seen_real.add(real)
                task_files.append(ui_file)
        except OSError:
            continue

    source = ext_cfg["id"]
    agent = ext_cfg["label"]
    sig_prefix = ext_cfg["sig_prefix"]

    total_events = 0
    seen_sessions = set()
    for ui_file in task_files:
        task_dir = ui_file.parent
        meta_file = task_dir / "task_metadata.json"
        try:
            sig = file_signature(ui_file)
            if meta_file.is_file():
                sig.extend(file_signature(meta_file))
        except OSError:
            continue
        meta_key = sig_prefix + str(ui_file)
        if meta_json(conn, meta_key) == sig:
            continue

        try:
            messages = json.loads(ui_file.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        if not isinstance(messages, list):
            meta_set_json(conn, meta_key, sig)
            continue

        default_model, default_prov = _load_task_metadata(task_dir)
        sid = task_dir.name
        project = ""
        events = []

        for idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                continue
            mtype = msg.get("type")
            say = msg.get("say")
            if mtype != "say" or say != "api_req_started":
                continue
            parsed = _parse_api_req_metrics(msg)
            if parsed is None:
                continue
            inp, cr, cw, out, cost, model, provider, req_text = parsed
            if not project and req_text:
                m_cwd = _CWD_TAG_RE.search(req_text)
                if m_cwd:
                    project = m_cwd.group(1).strip()
            ts_ms = iso_ms(msg.get("ts")) or sig[0] // 10**6  # else the file's time: the hub takes no call without one
            final_model = model or default_model or "unknown"
            final_prov = provider or default_prov or "unknown"
            ev_id = "%s:%s:%s" % (source, sid, str(msg.get("ts") or idx) + "-" + str(idx))
            events.append(
                make_event(
                    ev_id,
                    source,
                    sid,
                    agent,
                    final_prov,
                    final_model,
                    "turn",
                    ts_ms,
                    inp,
                    cr,
                    cw,
                    out,
                    reported_cost=cost,
                )
            )

        if events:
            conn.execute("DELETE FROM events WHERE source=? AND session=?", (source, sid))
            insert_events(conn, events)
            upsert_sessions(conn, [(source, sid, "", project)])
            total_events += len(events)
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(task_files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }


def ingest(conn, cline_dirs=None, roo_dirs=None, kilo_dirs=None):
    """Ingest Cline, Roo Code, and Kilo Code local VS Code extension task logs."""
    custom_map = (cline_dirs, roo_dirs, kilo_dirs)
    totals = {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    for cfg, custom in zip(_EXTENSIONS, custom_map):
        res = _ingest_extension(conn, cfg, custom_dirs=custom)
        for k in totals:
            totals[k] += res[k]
    return totals
