"""Antigravity's transcript, planner generations and recorded steps describe overlapping calls."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from ..config import HOME
from ..db import (
    COPY_PREFIX,
    copy_sqlite_safe,
    insert_events,
    insert_new_events,
    make_event,
    meta_json,
    meta_set_json,
    readonly_sqlite,
    upsert_sessions,
)
from .utils import (
    dedupe_paths, env_paths, file_signature, iso_ms, openbot_account_paths, parse_file_uri,
    t3_userdata_dirs, xdg_config_home,
)

# What the app itself says when the model is switched. This leaves the machine as the name of a model, so nothing a
# person typed may pass for it.
MODEL_SWITCH_RE = re.compile(
    r"<USER_SETTINGS_CHANGE>(?:(?!</USER_SETTINGS_CHANGE>).)*?The user changed setting `Model Selection` from "
    r"[^\n`]*? to ([A-Za-z0-9 ._()-]{1,64}?)\.(?=\s+No need|\s*</USER_SETTINGS_CHANGE>)", re.S
)
USER_REQUEST_RE = re.compile(r"<USER_REQUEST>.*</USER_REQUEST>", re.S)
MODEL_BLOB_RE = re.compile(
    rb"(gemini-[0-9a-z.\-]+|claude-[0-9a-z.\-]+|gpt-[0-9a-z.\-]+|swe-[0-9a-z.\-]+)"
)
_IGNORE_BLOB_MODELS = {"gemini-code-assist", "gemini-api", "claude-code"}


def _roots():
    for p in env_paths("TALLY_ANTIGRAVITY_DIRS") + env_paths("ANTIGRAVITY_DATA_DIR"):
        yield p.parent if p.name in ("brain", "conversations") else p
    for name in ("antigravity", "antigravity-cli", "antigravity-ide", "antigravity-acp",
                 "openbot-acp", "antigravity-backup"):
        yield HOME / ".gemini" / name
    yield HOME / ".config/antigravity"
    yield xdg_config_home(HOME) / "antigravity"
    dirs = t3_userdata_dirs(HOME) + [HOME / ".t3/dev"]
    for base in env_paths("T3CODE_HOME"):
        dirs.extend([base / "userdata", base / "dev"])
    for t3 in dirs:
        yield from sorted(t3.glob("providers/antigravity/*/antigravity-acp"))
    for name in ("antigravity-acp", "openbot-acp", ".gemini/antigravity*", ".gemini/openbot-acp"):
        yield from openbot_account_paths(HOME, name)
    for sub in ("conversations", "brain"):
        for directory in openbot_account_paths(HOME, sub):
            yield directory.parent


def _candidate_paths():
    return dedupe_paths(p / sub for p in _roots() for sub in ("brain", "conversations"))


SOURCE_META = [
    {
        "id": "antigravity",
        "label": "Antigravity",
        "paths_fn": _candidate_paths,
        "missing": "无本地记录",
        "missing_en": "No local logs found",
    }
]


def discover_roots(extra_roots=None):
    if extra_roots is None:
        extra_roots = [(hashlib.sha256(str(p).encode()).hexdigest()[:16], p) for p in _roots()]
    roots = []
    seen = set()
    for tag, root in extra_roots:
        root = Path(root)
        if not (root / "brain").is_dir() and not (root / "conversations").is_dir():
            continue
        try:
            real = root.resolve()
        except (OSError, RuntimeError):
            continue
        if real not in seen:
            roots.append((tag, root))
            seen.add(real)
    return roots


def _read_varint(buf, pos):
    if pos < len(buf) and buf[pos] < 128:
        return buf[pos], pos + 1
    res = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7
        if shift > 63:
            return None, n
    return None, n


def _fields(blob, numbers, strings, repeated=()):
    """Decode selected varints/bytes only. Skip prompts, response headers and step payloads."""
    if not blob:
        return {}
    data = {}
    pos = 0
    while pos < len(blob):
        tag, pos = _read_varint(blob, pos)
        if not tag:
            break
        key, wire = tag >> 3, tag & 7
        if wire == 0:
            value, pos = _read_varint(blob, pos)
            if key in numbers and value is not None:
                data.setdefault(key, value)
        elif wire == 2:
            size, pos = _read_varint(blob, pos)
            if size is None or pos + size > len(blob):
                break
            if key in repeated:
                data.setdefault(key, []).append(blob[pos:pos + size])
            elif key in strings:
                data[key] = blob[pos:pos + size]
            pos += size
        elif wire in (1, 5):
            pos += 8 if wire == 1 else 4
        else:
            break
    return data


def _ms(blob):
    t = _fields(blob, (1, 2), ())
    return 1000 * t.get(1, 0) + round(t.get(2, 0) / 1_000_000)


def _model(raw):
    text = raw.decode("ascii", "ignore") if isinstance(raw, bytes) else raw
    return text.strip() if isinstance(text, str) and re.fullmatch(r"[\w .()/-]{1,128}", text, re.ASCII) else ""


@dataclass
class Call:
    counts: tuple = (0, 0, 0, 0)
    ids: tuple = ()
    model: str = ""
    backend: str = ""
    time: int = 0
    failed: bool = False
    checkpoint: bool = False
    ttft: int = 0
    duration: int = 0
    origin: tuple = ()
    retries: list = field(default_factory=list)


def _usage(blob):
    # exa.codeium_common_pb.ModelUsageStats. Thinking and response are components of output.
    u = _fields(blob, (1, 2, 3, 4, 5, 9, 10), (7, 11, 12))
    output = u.get(3) or u.get(9, 0) + u.get(10, 0)
    ids = tuple((k, u[k]) for k in (11, 12, 7) if u.get(k))
    model = "gemini-4-neon-xhigh" if u.get(1) == 1535 else ""
    return Call((u.get(2, 0), u.get(5, 0), u.get(4, 0), output), ids, model)


def _attempts(call, primary, retries):
    # RetryInfo often repeats the primary, even on a successful first attempt.
    mirrored = False
    for blob in retries:
        info = _fields(blob, (), (2, 3))
        if primary and not mirrored and info.get(2) == primary:
            mirrored = True
            call.failed |= bool(info.get(3))
            continue
        attempt = _usage(info.get(2, b""))
        if not any(attempt.counts):
            call.failed |= bool(info.get(3))
            continue
        if (any(key in call.ids for key in attempt.ids) or
                (not mirrored and not attempt.ids and not call.ids and call.counts == attempt.counts)):
            mirrored = True
            call.failed |= bool(info.get(3))
            continue
        call.retries.append(attempt)


def _generation(blob):
    # CortexStepGeneratorMetadata.step_indices is packed. The first index owns the usage.
    root = _fields(blob, (2,), (1, 2, 5))
    chat = root.get(1, b"")
    m = _fields(chat, (), (4, 9, 11, 12, 19, 21), (17, 20))
    call = _usage(m.get(4, b""))
    call.model = _model(m.get(21)) or call.model
    call.backend = _model(m.get(19))
    if not m and MODEL_BLOB_RE.fullmatch(chat) and chat.decode() not in _IGNORE_BLOB_MODELS:
        call.backend = chat.decode()  # Early simple model-only records.
    start = _fields(m.get(9, b""), (), (4,))
    call.time = _ms(start.get(4, b""))
    call.ttft = _ms(m.get(11, b""))
    call.duration = call.ttft + _ms(m.get(12, b""))
    call.failed = bool(root.get(5))
    _attempts(call, m.get(4), m.get(17, ()))
    index = root.get(2)
    if isinstance(index, bytes):
        index, _ = _read_varint(index, 0)
    if index is None:
        for pair in m.get(20, ()):
            kv = _fields(pair, (), (1, 2))
            if kv.get(1) == b"last_step_index" and kv.get(2, b"").isdigit() and len(kv[2]) <= 10:
                index = int(kv[2]) + 1
    return index, call


def _step(blob, kind, status):
    m = _fields(blob, (), (1, 8, 9, 20, 24), (28,))
    if not m.get(9) and not m.get(28):
        return None
    call = _usage(m.get(9, b""))
    call.time = _ms(m.get(1, b"")) or _ms(m.get(8, b""))
    call.checkpoint = kind == 23
    call.failed = status in (6, 7)
    model = _fields(m.get(24, b""), (), (8, 12))
    call.model = _model(model.get(8)) or call.model
    call.backend = _model(model.get(12))
    origin = _fields(m.get(20, b""), (2,), (4,))
    if re.fullmatch(rb"[A-Za-z0-9_-]{1,128}", origin.get(4, b"")):
        call.origin = (origin[4].decode(), origin.get(2, 0))
    _attempts(call, m.get(9), m.get(28, ()))
    return call


def _merge(target, other):
    target.counts = tuple(a or b for a, b in zip(target.counts, other.counts))
    target.ids += tuple(key for key in other.ids if key not in target.ids)
    target.model = target.model or other.model
    target.backend = target.backend or other.backend
    target.time = target.time or other.time
    target.failed |= other.failed
    target.ttft = other.ttft or target.ttft
    target.duration = other.duration or target.duration
    # The same RetryInfo list can accompany both the step and its generation. Without
    # an id, pair only matching positions here, never two attempts in the same list.
    for n, retry in enumerate(other.retries):
        if n < len(target.retries) and not retry.ids and not target.retries[n].ids:
            if retry.counts == target.retries[n].counts:
                continue
        target.retries.append(retry)


def _database(path):
    calls, requests = {}, {}
    fallback = ""
    with closing(readonly_sqlite(path, timeout=2)) as src:
        src.execute("PRAGMA mmap_size=8388608")
        src.execute("BEGIN")  # The step and generation must come from the same WAL snapshot.
        cols = {row[1] for row in src.execute("PRAGMA table_info(steps)")}
        if {"idx", "metadata"} <= cols:
            names = [k if k in cols else "NULL" for k in ("step_type", "status")]
            for i, blob, kind, status in src.execute("SELECT idx,metadata,%s,%s FROM steps" % tuple(names)):
                if not isinstance(blob, bytes):
                    continue
                step = _step(blob, kind, status)
                if step:
                    calls[i] = step
                    for key in step.ids:
                        requests[key] = i
        if src.execute("PRAGMA table_info(gen_metadata)").fetchone():
            for idx, blob in src.execute("SELECT idx,data FROM gen_metadata ORDER BY idx"):
                if not isinstance(blob, bytes):
                    continue
                i, gen = _generation(blob)
                fallback = fallback or gen.backend
                i = next((requests[key] for key in gen.ids if key in requests), i)
                if i is None:
                    i = "gen%d" % idx
                if i not in calls:
                    calls[i] = gen
                elif gen.ids and calls[i].ids and not any(k in calls[i].ids for k in gen.ids):
                    calls[i].retries.append(gen)
                else:
                    _merge(calls[i], gen)
    return calls, fallback


def _extract_project_from_uris(raw_uris):
    """Parse Antigravity conversation_summaries.workspace_uris JSON array into a project path."""
    if not raw_uris:
        return ""
    try:
        uris = json.loads(raw_uris)
    except (TypeError, ValueError):
        return parse_file_uri(raw_uris)
    if isinstance(uris, list):
        for uri in uris:
            parsed = parse_file_uri(uri)
            if parsed:
                return parsed
    elif isinstance(uris, str):
        return parse_file_uri(uris)
    return ""


def _transcript(path, calls, retired):
    current = ""
    unindexed = {key: i for i, call in calls.items() if isinstance(i, str) for key in call.ids}
    with path.open(encoding="utf-8", errors="ignore") as handle:
        for line_no, line in enumerate(handle):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            source = obj.get("source")
            if source == "USER_EXPLICIT":
                content = obj.get("content")
                if isinstance(content, str) and "Model Selection" in content:
                    match = MODEL_SWITCH_RE.search(USER_REQUEST_RE.sub("", content))
                    if match:
                        current = match.group(1).strip() or current
            checkpoint = obj.get("type") == "CHECKPOINT"
            if source != "MODEL" and not checkpoint:
                continue
            try:
                counts = tuple(max(0, int(obj.get(key) or 0)) for key in (
                    "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens"))
            except (ValueError, TypeError, OverflowError):
                continue
            if not any(counts):
                continue
            i = obj.get("step_index")
            if not isinstance(i, int):
                i = int(i) if isinstance(i, str) and i.isdigit() and len(i) <= 10 else "line%d" % line_no
            response = obj.get("response_id")
            key = (11, response.encode()) if isinstance(response, str) and response else None
            if key in unindexed:
                old = unindexed.pop(key)
                _merge(calls.setdefault(i, Call()), calls.pop(old))
                retired.append(old)
            call = calls.setdefault(i, Call())
            if key and key not in call.ids:
                if any(k == 11 for k, _ in call.ids):
                    # A retry can replace a response at the same step. The last snapshot
                    # retains the historical step id, earlier responses get request ids.
                    previous = call
                    attempts, previous.retries = previous.retries, []
                    call = next((r for r in attempts if key in r.ids), Call(ids=(key,)))
                    call.origin = previous.origin
                    call.retries = [r for r in attempts if r is not call] + [previous]
                    calls[i] = call
                else:
                    call.ids += (key,)
            explicit = _model(obj.get("model"))
            current = explicit or current
            call.model = explicit or call.model or current
            call.time = iso_ms(obj.get("created_at")) or call.time
            call.checkpoint |= checkpoint
            call.failed |= bool(obj.get("error") or obj.get("error_code") or obj.get("status") in ("ERROR", "CANCELED"))
            call.counts = tuple(a or b for a, b in zip(counts, call.counts))


def _event(event_id, session, call, fallback_model, fallback_ms):
    raw = call.model or call.backend or fallback_model or "unknown"
    model = call.backend if raw.startswith("MODEL_PLACEHOLDER_") and call.backend else raw
    return make_event(event_id, "antigravity", session, "Antigravity", "google", model,
                      "compaction" if call.checkpoint else "turn", call.time or fallback_ms, *call.counts,
                      raw_model=raw, fingerprint=call.backend or raw,
                      duration_ms=None if call.failed else call.duration or None,
                      ttft_ms=None if call.failed else call.ttft or None)


def _request_key(ids):
    key, value = ids[0]
    return "%d-%s" % (key, hashlib.sha256(value).hexdigest()[:32])


def _read(path, conversation, conv_db_path, prefix, conn=None):
    calls, fallback = _database(conv_db_path) if conv_db_path else ({}, "")
    retired, rows, seen = [], [], set()
    if path:
        _transcript(Path(path), calls, retired)
    fallback_ms = int(Path(path or conv_db_path).stat().st_mtime * 1000)
    for i, call in calls.items():
        if not any(call.counts):
            continue
        # Older stores and transcript-only resumes may omit source_trajectory_step_info.
        # Keep the first observed step locally. Never send provider request ids to the hub.
        if conn is not None and call.ids and not call.origin:
            key = "antigravity_request:" + _request_key(call.ids)
            owner = meta_json(conn, key)
            if owner:
                call.origin = tuple(owner)
            else:
                meta_set_json(conn, key, [conversation, i])
        session, step = call.origin or (conversation, i)
        event_id = "%s:%s:%s" % (prefix, session, step)
        duplicate = any(k in seen for k in call.ids)
        if duplicate or session != conversation or step != i:
            retired.append(i)
        if not duplicate:
            rows.append(_event(event_id, session, call, fallback, fallback_ms))
        seen.update(call.ids)
    for i, call in calls.items():
        session, step = call.origin or (conversation, i)
        for n, retry in enumerate(call.retries):
            if any(k in seen for k in retry.ids):
                continue
            seen.update(retry.ids)
            retry.checkpoint = call.checkpoint
            if retry.ids:
                event_id = "%s:request:%s" % (prefix, _request_key(retry.ids))
            else:
                event_id = "%s:%s:%s:retry%d" % (prefix, session, step, n)
            rows.append(_event(event_id, session, retry, call.model or call.backend, call.time or fallback_ms))
    return rows, ["%s:%s:%s" % (prefix, conversation, i) for i in retired]


def parse_antigravity(path, conversation, conv_db_path=None, event_prefix="antigravity"):
    """Read a single conversation, including calls that never reached the transcript."""
    try:
        return _read(path, conversation, conv_db_path, event_prefix)[0]
    except sqlite3.Error:
        return _read(path, conversation, None, event_prefix)[0] if path else []


def _sync_root_summaries(conn, root, tag):
    """Sync workspace project paths using WAL-safe SQLite backup.

    Titles are left out: many are the start of an answer, which is conversation, and nothing tells those apart."""
    summaries_db = Path(root) / "conversation_summaries.db"
    if not summaries_db.is_file():
        return 0
    try:
        sig = file_signature(summaries_db)
    except OSError:
        return 0
    meta_key = "antigravity_titles_v2:" + tag
    if meta_json(conn, meta_key) == sig:
        return 0

    try:
        with tempfile.TemporaryDirectory(prefix=COPY_PREFIX % os.getpid()) as td:
            tmp = Path(td) / "copy.db"
            copy_sqlite_safe(summaries_db, tmp, timeout=5)
            src = readonly_sqlite(tmp, timeout=5)
            try:
                cols = {r[1] for r in src.execute("PRAGMA table_info(conversation_summaries)")}
                has_ws = "workspace_uris" in cols
                if not has_ws:
                    return 0
                query = "SELECT conversation_id, workspace_uris FROM conversation_summaries"
                rows = [
                    ("antigravity", r["conversation_id"], "", _extract_project_from_uris(r["workspace_uris"]))
                    for r in src.execute(query)
                ]
            finally:
                src.close()
    except (OSError, sqlite3.Error):
        return 0

    upsert_sessions(conn, rows)
    meta_set_json(conn, meta_key, sig)
    return len(rows)


def ingest(conn, roots=None):
    discovered = discover_roots(roots)
    total_files = total_events = total_sessions = 0
    # A copied transcript may survive in a different home from its database.
    sources, transcripts, stores = [], {}, {}
    for tag, root in discovered:
        paths = {p.parts[-4]: p for p in (root / "brain").glob("*/.system_generated/logs/transcript.jsonl")}
        databases = {p.stem: p for p in (root / "conversations").rglob("*.db")}
        transcripts.update(paths)
        stores.update(databases)
        sources.append((tag, root, paths, databases))
    for tag, root, paths, databases in sources:
        for conversation in sorted(paths.keys() | databases.keys()):
            path = paths.get(conversation) or transcripts.get(conversation)
            database = databases.get(conversation) or stores.get(conversation)
            total_files += 1
            key = "antigravity_file_v7:%s:%s" % (tag, conversation)
            try:
                sig = [file_signature(p) if p else None for p in (path, database)]
                # Opening a read-only WAL database can create an empty sidecar.
                if database and len(sig[1]) == 4 and not sig[1][-1]:
                    sig[1] = sig[1][:2]
                if meta_json(conn, key) == sig:
                    continue
                try:
                    events, retired = _read(path, conversation, database, "antigravity", conn)
                except sqlite3.Error:
                    if not path:
                        continue
                    events, retired = _read(path, conversation, None, "antigravity")
                    sig = None  # Try the database again, even if the lock leaves its timestamp unchanged.
            except OSError:
                continue

            # A fork preserves SourceTrajectoryStepInfo. Keep the original's id, time and model even
            # when the copy is found later. Only retract positively identified copies, never missing files.
            if retired:
                conn.executemany("DELETE FROM events WHERE id=?", ((k,) for k in retired))
                insert_new_events(conn, (e for e in events if e[2] != conversation))
                events_here = [e for e in events if e[2] == conversation]
            else:
                events_here = events
            if sig is None:
                insert_new_events(conn, events_here)
            else:
                insert_events(conn, events_here)
            upsert_sessions(conn, [("antigravity", conversation, "", "")])
            if sig is not None:
                meta_set_json(conn, key, sig)
            total_events += len(events)
            total_sessions += 1
        _sync_root_summaries(conn, root, tag)

    if discovered:
        conn.execute("DELETE FROM meta WHERE k GLOB 'antigravity_file_v[3456]:*'")
        meta_set_json(conn, "antigravity_roots", [tag for tag, _ in discovered])
    return {"files": total_files, "events": total_events, "sessions": total_sessions,
            "excluded": 0, "roots": len(discovered)}
