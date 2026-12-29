"""Cline / Roo Code / Zoo Code / Kilo Code ingestor.

Extensions keep VS Code globalStorage tasks/*/ui_messages.json. Current Cline (extension and CLI) keeps
~/.cline/data/sessions/<id>/<id>.messages.json instead. Checked against the source of cline/cline, RooCodeInc/Roo-Code
and Zoo-Code-Org/Zoo-Code.
"""

import json
import re
from pathlib import Path

from ..config import HOME
from ..db import insert_events, insert_new_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (
    BAD_ROW,
    dedupe_paths,
    env_paths,
    file_signature,
    iso_ms,
    number,
    read_json,
    vscode_global_storage_dirs,
)

_EXTENSIONS = (
    {
        "id": "cline",
        "label": "Cline",
        "ext_id": "saoudrizwan.claude-dev",
        "env_var": "TALLY_CLINE_DIRS",
        "sig_prefix": "cline_task_v3:",  # v3: every task is read once more, for the kind of the sub-agents' totals
    },
    {
        "id": "roo_code",
        "label": "Roo Code",
        "ext_id": "rooveterinaryinc.roo-cline",
        "env_var": "TALLY_ROO_DIRS",
        "sig_prefix": "roo_code_task_v2:",
        "tokens_in_holds_cache": True,
    },
    {
        "id": "kilo_code",
        "label": "Kilo Code",
        "ext_id": "kilocode.kilo-code",
        "env_var": "TALLY_KILO_DIRS",
        "sig_prefix": "kilo_code_task_v2:",
        "tokens_in_holds_cache": True,
    },
    {
        "id": "zoo_code",
        "label": "Zoo Code",
        "ext_id": "zoocodeorganization.zoo-code",
        "env_var": "TALLY_ZOO_DIRS",
        "sig_prefix": "zoo_code_task_v2:",
        "tokens_in_holds_cache": True,
    },
)

_ABSOLUTE = re.compile(r"(/|[A-Za-z]:[\\/]|\\\\)[^\r\n]*")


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
    if ext_cfg["id"] == "cline":
        candidates.extend(d / "tasks" for d in _cline_data_dirs())
    elif ext_cfg["id"] == "roo_code":
        candidates.append(HOME / ".vscode-mock/global-storage/tasks")  # the Roo CLI
    return dedupe_paths(candidates)


def _cline_data_dirs():
    return dedupe_paths(
        env_paths("CLINE_DATA_DIR") + [p / "data" for p in env_paths("CLINE_DIR")] + [HOME / ".cline/data"]
    )


def discover_sessions_dirs(custom_dirs=None):
    if custom_dirs is not None:
        return dedupe_paths([custom_dirs] if isinstance(custom_dirs, (str, Path)) else custom_dirs)
    return dedupe_paths(
        env_paths("TALLY_CLINE_SESSIONS_DIR")
        + env_paths("CLINE_SESSION_DATA_DIR")
        + [d / "sessions" for d in _cline_data_dirs()]
    )


_PARTLY = {
    "cline": "Calls of messages deleted before Tally saw them are not counted.",
    "roo_code": "Context condensing keeps only its price, so its tokens are not counted.",
    "zoo_code": "Context condensing keeps only its price, so its tokens are not counted.",
}

SOURCE_META = [
    {
        "id": cfg["id"],
        "label": cfg["label"],
        "paths_fn": (lambda c=cfg: discover_tasks_dirs(c) + (discover_sessions_dirs() if c["id"] == "cline" else [])),
        "missing": "无本地扩展任务记录",
        "missing_en": "No local extension task logs found",
        "checked": "code",
        **({"partly": _PARTLY[cfg["id"]]} if cfg["id"] in _PARTLY else {}),
    }
    for cfg in _EXTENSIONS
]


def _load_task_metadata(task_dir):
    """Read optional `task_metadata.json` for model usage hints."""
    meta_file = task_dir / "task_metadata.json"
    if not meta_file.is_file():
        return "", ""
    try:
        data = read_json(meta_file)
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


def _folder(value):
    return value if isinstance(value, str) and _ABSOLUTE.fullmatch(value) else ""


def _task_folder(task_dir, histories):
    """The folder a task ran in, from the extension's own record of it: Roo and Zoo keep one beside the messages, Cline
    one list for all tasks. Never from the messages: they hold what was typed, and it can look like anything."""

    def read(path):
        try:
            return read_json(path)
        except (OSError, ValueError):
            return None

    item = read(task_dir / "history_item.json")
    if isinstance(item, dict) and _folder(item.get("workspace")):
        return item["workspace"]
    path = task_dir.parent.parent / "state/taskHistory.json"
    if path not in histories:
        rows = read(path)
        histories[path] = {
            str(r.get("id")): _folder(r.get("cwdOnTaskInitialization"))
            for r in (rows if isinstance(rows, list) else ()) if isinstance(r, dict)
        }
    return histories[path].get(task_dir.name, "")


def _parse_api_req_metrics(entry):
    """Extract (in, cache_read, cache_write, out, cost, model, provider, protocol) or None."""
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
        raw_in = number(_pick("tokensIn", "inputTokens"))
        out = number(_pick("tokensOut", "outputTokens"))
        cw = number(_pick("cacheWrites", "cacheWriteTokens"))
        cr = number(_pick("cacheReads", "cacheReadTokens"))
    except BAD_ROW:
        return None

    raw_cost = _pick("cost")
    cost = None
    if raw_cost is not None:
        try:
            cval = float(raw_cost)
            if 0 < cval < 10**6:
                cost = cval
        except (TypeError, ValueError):
            cost = None

    if not (raw_in or out or cw or cr or cost is not None):
        return None

    model = str(_pick("modelId", "model", "apiModelId") or "").strip()
    provider = str(_pick("apiProvider", "provider", "apiProtocol") or "").strip().lower()
    return raw_in, cr, cw, out, cost, model, provider, payload.get("apiProtocol")


def _several_subagents(status, inp, out):
    """Whether a `subagent_usage` total is known to hold several calls: the `subagent` status before it lists the
    sub-agents it adds up, and two or more of them have numbers of their own, which give this total. One sub-agent may
    have made one call or many, and nothing says which. (SubagentToolHandler.ts of v3.89.2, message-translator.ts of
    commit 9989d14.)
    """
    try:
        data = json.loads(status)
        each = [(number(a.get("inputTokens")), number(a.get("outputTokens"))) for a in data["items"]]
    except (KeyError, *BAD_ROW):
        return False
    called = [used for used in each if any(used)]
    return len(called) > 1 and [sum(column) for column in zip(*called)] == [inp, out]


def _message_id(conn, prefix, ts, idx, taken):
    """The id of one request: its time and its place in the list, as released Tally made it.

    The place moves when an earlier message is deleted, so a request counted before keeps the id it has here.
    """
    ev_id = "%s%s-%d" % (prefix, ts or idx, idx)
    if ts:
        start = "%s%s-" % (prefix, ts)
        had = [r[0] for r in conn.execute(
            "SELECT id FROM events WHERE id >= ? AND id < ? ORDER BY calls DESC, id", (start, start[:-1] + "."))]
        if ev_id not in had or ev_id in taken:
            ev_id = next((i for i in had if i not in taken), ev_id)
    taken.add(ev_id)
    return ev_id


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
    histories = {}
    for ui_file in task_files:
        task_dir = ui_file.parent
        meta_file = task_dir / "task_metadata.json"
        try:
            sig = file_signature(ui_file)
            for extra in (meta_file, task_dir / "history_item.json"):
                if extra.is_file():
                    sig.extend(file_signature(extra))
        except OSError:
            continue
        meta_key = sig_prefix + str(ui_file)
        state = meta_json(conn, meta_key)
        if state == sig:
            continue

        try:
            messages = read_json(ui_file)
        except (OSError, ValueError):
            continue
        if messages is None:
            continue
        if not isinstance(messages, list):
            meta_set_json(conn, meta_key, sig)
            continue

        default_model, default_prov = _load_task_metadata(task_dir)
        sid = task_dir.name
        events = []
        taken = set()
        status = ""  # what the last `subagent` message said

        for idx, msg in enumerate(messages):
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "say" and msg.get("say") == "subagent":
                status = msg.get("text")
            # subagent_usage is the only record of what Cline's sub-agents used. deleted_api_reqs adds up calls that
            # were counted while their messages were still there.
            if msg.get("type") != "say" or msg.get("say") not in ("api_req_started", "subagent_usage"):
                continue
            parsed = _parse_api_req_metrics(msg)
            if parsed is None:
                continue
            inp, cr, cw, out, cost, model, provider, protocol = parsed
            ts_ms = iso_ms(msg.get("ts")) or sig[0] // 10**6  # else the file's time: the hub takes no call without one
            final_model = model or default_model or "unknown"
            final_prov = provider or default_prov or "unknown"
            # Roo and its forks give the whole prompt as tokensIn once they say which protocol it was.
            if ext_cfg.get("tokens_in_holds_cache") and protocol and inp >= cr + cw:
                inp -= cr + cw
            total = msg.get("say") == "subagent_usage" and _several_subagents(status, inp, out)
            ev_id = _message_id(conn, "%s:%s:" % (source, sid), msg.get("ts"), idx, taken)
            events.append(
                make_event(
                    ev_id,
                    source,
                    sid,
                    agent,
                    final_prov,
                    final_model,
                    "session" if total else "turn",
                    ts_ms,
                    inp,
                    cr,
                    cw,
                    out,
                    reported_cost=cost,
                )
            )

        if events:
            insert_events(conn, events)
            upsert_sessions(conn, [(source, sid, "", _task_folder(task_dir, histories))])
            total_events += len(events)
            seen_sessions.add(sid)
        meta_set_json(conn, meta_key, sig)

    return {
        "files": len(task_files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": 0,
    }


def _reply_event(msg, sid, manifest, imported, legacy):
    """The row of one reply in a messages file, or None."""
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        return None
    m = msg.get("metrics") or {}
    info = msg.get("modelInfo") or {}
    ms = iso_ms(msg.get("ts"))
    if not ms or (imported and ms < imported):
        return None
    # A resumed old task gets the whole task's total on its last old reply, without a model.
    if legacy and str(info.get("provider") or "unknown") == "unknown":
        return None
    inp, cr, cw, out = (number(m.get(k)) for k in ("inputTokens", "cacheReadTokens", "cacheWriteTokens", "outputTokens"))
    if not (inp or cr or cw or out):
        return None
    if inp >= cr + cw:
        inp -= cr + cw
    cost = m.get("cost")
    return make_event(
        "cline:msg:%s" % (msg.get("id") or "%s:%d" % (sid, ms)),
        "cline",
        sid,
        "Cline",
        str(info.get("provider") or manifest.get("provider") or "unknown"),
        str(info.get("id") or manifest.get("model") or "unknown"),
        "turn",
        ms,
        inp,
        cr,
        cw,
        out,
        reported_cost=cost if type(cost) in (int, float) and 0 < cost < 10**6 else None,
    )


def _ingest_sessions(conn, custom_dirs=None):
    """Current Cline: one messages file per agent in <sessions>/<id>/, with the numbers on each reply."""
    totals = {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    seen_sessions = set()
    for root in discover_sessions_dirs(custom_dirs):
        for path in sorted(root.glob("*/*.messages.json")):
            totals["files"] += 1
            sid = path.parent.name
            manifest_path = path.parent / (sid + ".json")
            try:
                sig = file_signature(path)
                if manifest_path.is_file():
                    sig.extend(file_signature(manifest_path))
                key = "cline_session_v1:" + str(path)
                if meta_json(conn, key) == sig:
                    continue
                document = read_json(path)
                manifest = read_json(manifest_path) if manifest_path.is_file() else {}
                if document is None or manifest is None:
                    continue
                messages = document["messages"]
                extra = manifest.get("metadata") or {}
                started = iso_ms(manifest.get("started_at"))
                # An imported history was counted by the tool it came from.
                imported = extra.get("importedFrom")
                imported = iso_ms(imported.get("importedAt")) if isinstance(imported, dict) else None
                legacy = extra.get("legacyTask") or extra.get("migratedFromLegacyTask")
                own, copies = [], []
                for msg in messages:
                    try:
                        event = _reply_event(msg, sid, manifest, imported, legacy)
                    except BAD_ROW:
                        continue
                    if event:
                        # A restored or forked session starts with the earlier one's messages.
                        (copies if started and event[9] < started else own).append(event)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
            insert_events(conn, own)
            insert_new_events(conn, copies)
            if own:
                project = _folder(manifest.get("cwd")) or _folder(manifest.get("workspace_root"))
                upsert_sessions(conn, [("cline", sid, "", project)])
                totals["events"] += len(own)
                seen_sessions.add(sid)
            meta_set_json(conn, key, sig)
    totals["sessions"] = len(seen_sessions)
    return totals


def ingest(conn, cline_dirs=None, roo_dirs=None, kilo_dirs=None, zoo_dirs=None, cline_sessions_dirs=None):
    """Ingest the local task and session logs of Cline, Roo Code, Kilo Code and Zoo Code."""
    custom = [cline_dirs, roo_dirs, kilo_dirs, zoo_dirs, cline_sessions_dirs]
    if any(dirs is not None for dirs in custom):
        custom = [[] if dirs is None else dirs for dirs in custom]  # told where to look: look nowhere else
    totals = _ingest_sessions(conn, custom[4])
    for cfg, dirs in zip(_EXTENSIONS, custom):
        res = _ingest_extension(conn, cfg, custom_dirs=dirs)
        for k in totals:
            totals[k] += res[k]
    return totals
