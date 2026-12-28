"""Codex CLI / Desktop ingestor: .jsonl + .jsonl.zst, chronological order, DS Bot exclusion."""

import glob
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

try:
    from compression import zstd as _stdlib_zstd
except ImportError:  # Python < 3.14
    _stdlib_zstd = None

try:
    import zstandard as _zstandard_pkg
except ImportError:
    _zstandard_pkg = None

from ..config import HOME
from ..db import (
    insert_events,
    make_event,
    meta_json,
    meta_set,
    meta_set_json,
    readonly_sqlite,
    upsert_sessions,
)
from . import plans
from .utils import (
    LineScan,
    dedupe_paths,
    env_paths,
    is_dsbot_temp_dir,
    iso_ms,
    openbot_account_paths,
    rollout_sort_key,
    t3_userdata_dirs,
)

SESSION_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
STATE_NUM_RE = re.compile(r"state_(\d+)\.sqlite$")

def _resolve_roots(codex_root=None):
    """Every CODEX_HOME on this machine. TALLY_CODEX_DIR may list several, separated by commas."""
    if codex_root is not None:
        return [Path(codex_root).expanduser()]
    for var in ("TALLY_CODEX_DIR", "CODEX_HOME"):
        found = env_paths(var, split_comma=True)
        if found:
            break
    # Other tools' account folders have a `sessions` too; only Codex sorts its own by year.
    years = openbot_account_paths(HOME, "sessions/[0-9][0-9][0-9][0-9]")
    return dedupe_paths((found or [HOME / ".codex"]) + [p.parent.parent for p in years])


SOURCE_META = [
    {
        "id": "codex",
        "label": "Codex",
        "paths_fn": _resolve_roots,
        "missing": "无本地日志",
        "missing_en": "No local logs found",
        "meta_excluded_key": "codex_excluded_dsbot",
    }
]


def _state_db_sort_key(path_str):
    m = STATE_NUM_RE.search(path_str)
    return (int(m.group(1)) if m else -1, path_str)


def _latest_state_db(codex_root):
    candidates = sorted(glob.glob(str(Path(codex_root) / "state_*.sqlite")), key=_state_db_sort_key)
    return Path(candidates[-1]) if candidates else None


def _load_codex_thread_meta(codex_root):
    """Read thread titles, working directories, and originators from latest state_*.sqlite.

    Returns (session_rows, excluded_session_ids).
    """
    db_path = _latest_state_db(codex_root)
    if not db_path:
        return [], set()
    rows = []
    excluded = set()
    try:
        src = readonly_sqlite(db_path, timeout=5)
        try:
            cols = {r[1] for r in src.execute("PRAGMA table_info(threads)")}
            has_orig = "originator" in cols
            # `title` starts as the first message, which is conversation. Only `name`, given by somebody or by Codex, counts.
            title = "coalesce(name, '')" if "name" in cols else "''"
            sql = "SELECT id, %s AS title, cwd, %s AS originator FROM threads" % (title, "originator" if has_orig else "''")
            for r in src.execute(sql):
                sid = r["id"]
                cwd = r["cwd"] or ""
                orig = (r["originator"] or "").strip().lower()
                if orig == "ds-bot" or is_dsbot_temp_dir(cwd):
                    excluded.add(sid)
                else:
                    rows.append(("codex", sid, r["title"] or "", cwd))
        finally:
            src.close()
    except sqlite3.Error:
        return [], set()
    return rows, excluded


def _read_zst_lines(path):
    """Stream the lines of a .jsonl.zst rollout using stdlib compression.zstd, zstandard, or the zstd CLI."""
    if _stdlib_zstd is not None:
        with _stdlib_zstd.open(path, "rb") as handle:
            yield from handle
    elif _zstandard_pkg is not None:
        with open(path, "rb") as src, _zstandard_pkg.ZstdDecompressor().stream_reader(src) as reader:
            yield from io.BufferedReader(reader)
    else:
        zstd_bin = shutil.which("zstd")
        if not zstd_bin:
            raise OSError("zstd decompressor unavailable (upgrade to Python 3.14+ or install zstd CLI)")
        with subprocess.Popen([zstd_bin, "-dcq", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            yield from proc.stdout
        if proc.returncode:
            raise OSError("zstd failed on %s" % path)


def _stat_mark(st):
    return [int(st.st_mtime_ns), int(st.st_size)]


def _base_rollout_id(path):
    """Canonical filename stem shared between foo.jsonl and foo.jsonl.zst."""
    name = Path(path).name
    if name.endswith(".zst"):
        name = name[:-4]
    if name.endswith(".jsonl"):
        name = name[:-6]
    return name


def _discover_rollout_files(codex_dirs):
    files = []
    for root in codex_dirs:
        root_path = Path(root)
        if not root_path.exists():
            continue
        files.extend(root_path.rglob("rollout-*.jsonl"))
        files.extend(root_path.rglob("rollout-*.jsonl.zst"))
    files.sort(key=rollout_sort_key)
    return files


_HINTS = (b'"model', b"token_count", b"session_meta", b"turn_context")
_HEAD = re.compile(rb'\{"timestamp":"([^"]+)",(?:"ordinal":\d+,)?"type":"(\w+)","payload":\{(?:"type":"(\w+)")?')
_ITEM = re.compile(rb'"item":\{"type":"(?:Reasoning|AgentMessage)"')
_ITEM_START = re.compile(rb'"started_at_ms":(\d+)')
_MODEL_OUTPUT = {b"reasoning", b"custom_tool_call", b"function_call", b"local_shell_call", b"web_search_call", b"tool_search_call", b"compaction"}


class _Clock:
    """Times of the call being read. Codex logs them per turn only, but every line carries its own time.

    A call runs from the last thing the model was given (a message, a tool's result) to its last output. Its first
    output is known when it starts with reasoning or text; a tool call is logged only once it is complete.
    """

    def __init__(self, state=None):
        self.start, self.first, self.end = state or (None, None, None)

    @property
    def state(self):
        return [self.start, self.first, self.end]

    def see(self, raw):
        head = _HEAD.match(raw)
        if not head:
            return
        at, line, kind = head[1].decode(), head[2], head[3]
        if line == b"token_usage_record":
            self.end = at
        elif line == b"response_item":
            if kind in _MODEL_OUTPUT or (kind == b"message" and b'"role":"assistant"' in raw[:400]):
                self.end = at
            elif not (self.first or self.end):
                self.start = at
        elif kind == b"task_started":
            self.start, self.first, self.end = at, None, None
        elif kind == b"item_completed" and not self.first and _ITEM.search(raw[:400]):
            began = _ITEM_START.search(raw)
            self.first = int(began[1]) if began else None

    def close(self, at, output):
        """The call was counted at `at`: (duration, time to first output), and the next one may begin."""
        start, end = iso_ms(self.start), iso_ms(self.end)
        duration = end - start if start and end else None
        first = self.first - start if start and self.first else None
        self.start, self.first, self.end = at, None, None
        if duration and duration > 600_000 and output * 1000 < 5 * duration:
            return None, None  # the Mac slept, or the line was dead: hours like that would drown the average
        return duration, first


_DAMAGED = (OSError, EOFError, ValueError) + ((_stdlib_zstd.ZstdError,) if _stdlib_zstd else ())


def _wanted(lines, damage, clock):
    """Yield usage-bearing lines, and None for the rest so line numbers stay right. A read error goes to `damage`."""
    try:
        for raw in lines:
            clock.see(raw)
            yield raw if any(hint in raw for hint in _HINTS) else None
    except _DAMAGED as exc:
        damage.append(exc)


def _token_counts(usage):
    names = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")
    return [int(usage.get(name) or 0) for name in names]


def _rewritten(conn, path):
    """Whether a file that has been read before holds something else now. An archive has to be whole to count."""
    if path.suffix != ".zst":
        state = meta_json(conn, "codex_file_v4:" + str(path))
        return bool(state) and LineScan(path, state).reset
    known = (meta_json(conn, "codex_bad_v2:" + str(path)) or [0, meta_json(conn, "codex_zst_v1:" + str(path))])[1]
    if not known or known == _stat_mark(path.stat()):
        return False
    for _ in _read_zst_lines(path):
        pass
    return True


def _session_id_from_path(path):
    m = SESSION_RE.search(Path(path).name)
    return m.group(1) if m else _base_rollout_id(path)


def ingest(conn, codex_root=None):
    """Ingest every Codex home on this machine."""
    results = [_ingest_root(conn, root) for root in _resolve_roots(codex_root)]
    total = {key: sum(r[key] for r in results) for key in ("files", "events", "sessions", "excluded")}
    if codex_root is None:
        total["events"] += _ingest_t3_samples(conn)
    meta_set(conn, "codex_excluded_dsbot", total["excluded"])
    return total


def _ingest_t3_samples(conn):
    """Calls whose usage Codex never logged (some 0.17x versions); T3 Code watched them live and kept only those."""
    events = []
    for path in [p for d in t3_userdata_dirs(HOME) for p in sorted(d.glob("usage/codex-samples/*/*.jsonl"))]:
        key = "codex_sample_v1:" + str(path)
        state = meta_json(conn, key) or {"offset": 0, "model": None}
        try:
            lines = LineScan(path, state)
        except OSError:
            continue
        if not lines.changed:
            continue
        model = None if lines.reset else state["model"]
        for raw in lines:
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            payload = obj.get("payload") or {}
            if obj.get("type") == "turn_context":
                model = payload.get("model") or model
            if obj.get("type") != "token_usage_record" or not payload.get("response_id"):
                continue
            total_in, cached, written, output = _token_counts(payload.get("usage") or {})
            if not (total_in or output):
                continue
            events.append(make_event(
                "codex:sample:" + payload["response_id"], "codex", path.stem, "Codex", "openai", model or "unknown", "turn",
                iso_ms(obj.get("timestamp")), max(0, total_in - cached), cached, written, output,
            ))
        meta_set_json(conn, key, dict(lines.mark, model=model))
    insert_events(conn, events)
    return len(events)


def _ingest_root(conn, root):
    """Ingest Codex CLI / Desktop rollout logs (.jsonl and .jsonl.zst), excluding DS Bot threads."""
    codex_dirs = [root / "sessions", root / "archived_sessions"]
    files = _discover_rollout_files(codex_dirs)

    thread_rows, excluded_sessions = _load_codex_thread_meta(root)
    upsert_sessions(conn, thread_rows)
    persisted_extra_excluded = set(meta_json(conn, "codex_extra_excluded_v1") or [])
    known_excluded = excluded_sessions | persisted_extra_excluded

    # Remove any previously stored events for now-excluded DS Bot sessions
    if known_excluded:
        placeholders = ",".join("?" * len(known_excluded))
        conn.execute(
            "DELETE FROM events WHERE source='codex' AND session IN (%s)" % placeholders,
            tuple(known_excluded),
        )
        conn.execute(
            "DELETE FROM sessions WHERE source='codex' AND id IN (%s)" % placeholders,
            tuple(known_excluded),
        )

    # A log that shrank or holds something else was rewritten, and a damaged archive may be whole now: count that
    # session again from its first file. What its files say now is what counts; calls from files that are gone stay.
    rebuild = set()
    for path in files:
        try:
            if _rewritten(conn, path):
                rebuild.add(_session_id_from_path(path))
        except _DAMAGED:
            continue
    for path in files if rebuild else ():
        session = _session_id_from_path(path)
        if session in rebuild:
            prefix = "codex:%s:%s:" % (session, _base_rollout_id(path))
            conn.execute("DELETE FROM events WHERE source='codex' AND session=? AND substr(id, 1, ?)=?",
                         (session, len(prefix), prefix))
            keys = [kind + str(path) for kind in ("codex_file_v4:", "codex_zst_v1:", "codex_bad_v2:")]
            conn.executemany("DELETE FROM meta WHERE k=?", [(key,) for key in keys + ["codex_sess_v2:" + session]])
    # The running totals in the files that are left include what the files that are gone had counted.
    with_gaps = {session for session in rebuild if conn.execute(
        "SELECT 1 FROM events WHERE source='codex' AND session=? AND calls>0 AND id NOT LIKE 'codex:sample:%' LIMIT 1",
        (session,)).fetchone()}

    total_events = 0
    seen_sessions = set()
    extra_excluded = set(persisted_extra_excluded)
    held = set()
    done = 0
    limits = known_limits = meta_json(conn, plans.CODEX + str(root)) or []

    for path in files:
        session = _session_id_from_path(path)
        if session in known_excluded or session in held:
            continue
        is_zst = path.name.endswith(".zst")
        state = {"offset": 0, "line": 0, "model": None, "effort": None}
        try:
            st = path.stat()
            if is_zst:
                sig = _stat_mark(st)
                if meta_json(conn, "codex_zst_v1:" + str(path)) == sig:
                    continue
                lines = _read_zst_lines(path)
            else:
                state = meta_json(conn, "codex_file_v4:" + str(path)) or state
                lines = LineScan(path, state)
                if not lines.changed:
                    continue
        except OSError:
            continue
        fallback_ms = int(st.st_mtime * 1000)
        base_id = _base_rollout_id(path)
        counted_key = "codex_sess_v2:" + session
        counted = meta_json(conn, counted_key) or [0, 0, 0, 0]

        model = state.get("model")
        effort = state.get("effort")
        line_no = state.get("line") or 0
        events = []
        clock = _Clock(None if is_zst or lines.reset else state.get("clock"))
        skip_session = False
        joins = session in with_gaps

        damage = []
        for raw in _wanted(lines, damage, clock):
            idx = line_no
            line_no += 1
            if raw is None:
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            typ = obj.get("type")
            payload = obj.get("payload") or {}
            if typ == "session_meta":
                meta_obj = payload.get("meta") or {}
                model = payload.get("model") or meta_obj.get("model") or model
                cwd = payload.get("cwd") or meta_obj.get("cwd") or ""
                orig = (payload.get("originator") or meta_obj.get("originator") or "").strip().lower()
                if orig == "ds-bot" or is_dsbot_temp_dir(cwd):
                    skip_session = True
                    extra_excluded.add(session)
                    break
                if cwd:
                    upsert_sessions(conn, [("codex", session, "", cwd)])
                continue
            if typ == "turn_context":
                model = payload.get("model") or payload.get("model_id") or model
                eff = payload.get("effort") or payload.get("reasoning_effort")
                if eff:
                    effort = str(eff).strip()
                continue
            if typ != "event_msg":
                continue
            if payload.get("type") != "token_count":
                continue
            left = payload.get("rate_limits")
            if isinstance(left, dict):
                limits = plans.keep_codex(limits, left, iso_ms(obj.get("timestamp")))
            info = payload.get("info") or {}
            if not info.get("total_token_usage"):
                continue
            cur = _token_counts(info["total_token_usage"])
            if (joins or not any(counted)) and info.get("last_token_usage"):
                # A fork's running total starts at its parent's; only the call just made is its own.
                last = _token_counts(info["last_token_usage"])
                counted = [max(was, c - l) for was, c, l in zip(counted, cur, last)]
            joins = False
            delta = [cur[i] - counted[i] if cur[i] > counted[i] else 0 for i in range(4)]
            counted = [max(cur[i], counted[i]) for i in range(4)]
            if not any(delta):
                continue
            # OpenAI includes cached_input_tokens inside input_tokens; separate them cleanly.
            uncached_input = max(0, delta[0] - delta[1])
            ordinal = obj.get("ordinal")
            seq_part = str(ordinal) if ordinal is not None else ("line" + str(idx))
            base_model = model or "unknown"
            raw_m = ("%s (%s)" % (base_model, effort)) if (model and effort) else base_model
            duration_ms, ttft_ms = clock.close(obj.get("timestamp"), delta[3])
            events.append(make_event(
                "codex:%s:%s:%s" % (session, base_id, seq_part),
                "codex",
                session,
                "Codex",
                "openai",
                base_model,
                "turn",
                iso_ms(obj.get("timestamp")) or fallback_ms,
                uncached_input,
                delta[1],
                delta[2],
                delta[3],
                raw_model=raw_m,
                fingerprint=base_model,
                duration_ms=duration_ms,
                ttft_ms=ttft_ms,
            ))

        if damage:
            # Damaged or half-written archive: try again next time. The running totals in the session's later files
            # include its calls, so they wait for it, but not for more than a day.
            since = (meta_json(conn, "codex_bad_v2:" + str(path)) or [time.time()])[0]
            meta_set_json(conn, "codex_bad_v2:" + str(path), [since, _stat_mark(st)])
            if time.time() - since < 86_400:
                held.add(session)
            continue
        if skip_session:
            conn.execute("DELETE FROM events WHERE source='codex' AND session=?", (session,))
            conn.execute("DELETE FROM sessions WHERE source='codex' AND id=?", (session,))
            if is_zst:
                meta_set_json(conn, "codex_zst_v1:" + str(path), sig)
            else:
                meta_set_json(conn, "codex_file_v4:" + str(path), dict(lines.mark, line=line_no, model=model, effort=effort, clock=clock.state))
            continue

        insert_events(conn, events)
        total_events += len(events)
        if events:
            seen_sessions.add(session)
        meta_set_json(conn, counted_key, counted)
        if is_zst:
            meta_set_json(conn, "codex_zst_v1:" + str(path), sig)
        else:
            meta_set_json(conn, "codex_file_v4:" + str(path), dict(lines.mark, line=line_no, model=model, effort=effort, clock=clock.state))

        done += 1
        if done % 100 == 0:
            conn.commit()

    if limits != known_limits:
        meta_set_json(conn, plans.CODEX + str(root), limits)
    meta_set_json(conn, "codex_extra_excluded_v1", sorted(extra_excluded))
    excluded_total = len(excluded_sessions | extra_excluded)
    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": excluded_total,
    }
