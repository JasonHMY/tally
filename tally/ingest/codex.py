"""Codex CLI / Desktop ingestor: .jsonl + .jsonl.zst, chronological order, DS Bot exclusion.

A call is one response. Where the log has a `token_usage_record` for it, the response's id tells it apart; older lines
only have the thread's running total, which is compared with the other files of the session and with the sessions it
was forked from or that were forked from them, never with the file's own later lines (the total starts again). A fork
copies its parent's records with its calls; they give the copy the response's id, so whichever file is read first counts
the call and the other does not.

Not handled, as the event id names the file a call was read from:
- two machines with overlapping copies of one history (one has a session's first file, the other only a later one that
  repeats it) each send the shared calls, and the hub adds both;
- in the one re-read after an upgrade, a file that repeats a file already gone is counted beside the rows that one left;
- a fork of a fork that names no grandparent, with the fork between them gone, counts the grandparent's calls again;
- a response counted from its record alone has the record's id until its `token_count` is read, then that line's. A
  copy of the log cut between the two, on a second machine, keeps the first id, and the hub counts both. Not seen in
  the logs of two Macs. Waiting for the turn to end before counting a record would close it, and lose the last call of
  a process that died there;
- a deleted log that is restored takes back what was added in its place (`_give_back`) only on the machine whose
  database holds those rows. What was added on another machine is counted twice, unless it is taken out there first;
- a `token_count` followed in the same turn by the record of another response with the same numbers is taken for that
  response. Codex writes the record first; the other order is only there in case a version does not;
- a running total that cannot be read (something else than an object of counts where it belongs): where the next line
  states no usage of its own, the responses still waiting for their line come off what the total grew by. What the lost
  line said is then known only from this difference, so a call without a record is lost where the next line states its
  usage; a waiting response the total never held comes off too; and after a line that cannot be read as JSON nothing
  comes off, so a response counted from its record is counted again;
- only the last eight waiting records are carried to the next read. After a total was lost the older ones still come
  off; where the first one is lost only in a later read, they do not, and are counted again.
A `token_count` with `last_token_usage` but no `total_token_usage` (an empty object is none) is not counted: Codex writes
both or neither.
"""

import glob
import hashlib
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
    meta_get,
    meta_json,
    meta_set,
    meta_set_json,
    readonly_sqlite,
    upsert_sessions,
)
from . import plans
from .claude import _MODEL_NAME, request_text
from .utils import (
    LineScan,
    Pace,
    dedupe_paths,
    env_paths,
    is_dsbot_temp_dir,
    iso_ms,
    json_object,
    moment,
    name_of,
    nested,
    one_record,
    openbot_account_paths,
    rollout_sort_key,
    t3_userdata_dirs,
    text_of,
    timed,
    token_count,
)

SESSION_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
STATE_NUM_RE = re.compile(r"state_(\d+)\.sqlite$")
# The names Codex gives its rollouts, some with a second thread's id after the first.
_ROLLOUT = re.compile(r"rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-%s(_%s)?" % ((SESSION_RE.pattern[1:-1],) * 2))
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_EFFORT = re.compile(r"\w{1,20}", re.ASCII)
# `service_tier` as Codex records it (its "fast" is asked for as "priority"), in the words of the mark on the model.
_TIERS = {"priority": "fast", "fast": "fast", "ultrafast": "ultrafast", "flex": "flex"}

EXCLUDING = "codex_excluding"  # sessions of DS Bot that a run has found, until it is at its end: the next one leaves them out from the start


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
    xcode = sorted(HOME.glob("Library/Developer/Xcode/CodingAssistant/codex"))  # the home of Xcode's assistant
    return dedupe_paths((found or [HOME / ".codex"]) + [p.parent.parent for p in years] + xcode)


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
                cwd = text_of(r["cwd"])
                orig = text_of(r["originator"]).strip().lower()
                if orig == "ds-bot" or is_dsbot_temp_dir(cwd):
                    excluded.add(sid)
                else:
                    rows.append(("codex", sid, text_of(r["title"]), cwd))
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


def _safe_id(text):
    """Ids go to the hub. What does not look like one goes as a hash of itself."""
    text = str(text)
    return text if _ID.fullmatch(text) else "h" + hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]


def _model_name(value):
    return value if isinstance(value, str) and _MODEL_NAME.fullmatch(value) else None


def _base_rollout_id(path):
    """Canonical filename stem shared between foo.jsonl and foo.jsonl.zst."""
    name = Path(path).name
    if name.endswith(".zst"):
        name = name[:-4]
    if name.endswith(".jsonl"):
        name = name[:-6]
    return name if _ROLLOUT.fullmatch(name) else "rollout-" + _safe_id(" " + name)  # never as it stands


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


_HINTS = (b'"model', b"token_count", b"session_meta", b"turn_context", b"token_usage_record", b"task_started",
          b"thread_settings_applied")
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
    usage = nested(usage)
    return [token_count(usage.get(name)) for name in names]


def _uncached(total_in, cached, written):
    """OpenAI counts what was read from the cache, and what was written to it, inside input_tokens."""
    return max(0, total_in - cached - written)


def _seen_key(family, session, base_id):
    return "codex_seen_v2:%s:%s:%s" % (family, session, base_id)


def _family(conn, session):
    """The session a fork descends from, or else the session itself."""
    return meta_get(conn, "codex_family_v1:" + session) or session


def _join(conn, session, other):
    """`session` holds history of `other`, so they are one family, whichever was read first."""
    new, old = _family(conn, other), _family(conn, session)
    if new != old:
        start = "codex_seen_v2:%s:" % old
        conn.execute("UPDATE meta SET k = ? || substr(k, ?) WHERE k >= ? AND k < ?",
                     ("codex_seen_v2:%s:" % new, len(start) + 1, start, start[:-1] + ";"))
        conn.execute("UPDATE meta SET v=? WHERE k >= 'codex_family_v1:' AND k < 'codex_family_v1;' AND v=?", (new, old))
        for member in (old, session):
            meta_set(conn, "codex_family_v1:" + member, new)
    return new


def _counted(conn, family, own_key):
    """What tells the calls counted so far in a family apart (their running total, or the response's id): under
    `own_key`, and under its other keys."""
    own, others = set(), set()
    start = "codex_seen_v2:%s:" % family
    for key, value in conn.execute("SELECT k, v FROM meta WHERE k >= ? AND k < ?", (start, start[:-1] + ";")):
        (own if key == own_key else others).update(map(tuple, json.loads(value)))
    return own, others


def _rewritten(conn, path):
    """Whether a file that has been read before holds something else now. An archive has to be whole to count."""
    if path.suffix != ".zst":
        state = meta_json(conn, "codex_file_v6:" + str(path))
        return bool(state) and LineScan(path, state).reset
    known = (meta_json(conn, "codex_bad_v2:" + str(path)) or [0, meta_json(conn, "codex_zst_v3:" + str(path))])[1]
    if not known or known == _stat_mark(path.stat()):
        return False
    for _ in _read_zst_lines(path):
        pass
    return True


def _give_back(conn, session):
    """A database can hold calls of logs that are gone, added by hand from what T3 Code still knew of them: `t3:` in the
    id is one call, `run:` a whole run. Nothing in Tally adds such rows. A log of the session that is here again takes
    back what it accounts for: each of its calls one row of the same four numbers at the same time, and any call of a
    model the row for a whole run of it."""
    start = "codex:%s:" % session
    whole_run, one_call = start + "run:", start + "t3:"
    added = conn.execute("SELECT id, time, model, calls FROM events WHERE id >= ? AND id < ? OR id >= ? AND id < ?",
                         (whole_run, start + "run;", one_call, start + "t3;")).fetchall()
    if not any(calls for *_, calls in added):
        return
    theirs = {}  # by the digest of the four numbers, which is in the id: a row taken back has lost them
    for event_id, at, _, _ in added:
        if event_id.startswith(one_call):
            theirs.setdefault(event_id[len(one_call):].split("-")[0], []).append((at, event_id))
    models, pairs = set(), []
    for own_id, at, model, inp, cached, written, output in conn.execute(
            "SELECT id, time, model, input, cache_read, cache_write, output FROM events "
            "WHERE source='codex' AND session=? AND calls>0", (session,)):
        if own_id.startswith((whole_run, one_call)):
            continue
        models.add(model)
        # T3 may have counted what was written to the cache as input too, as this reader did up to 2.4.1.
        for four in {(inp, cached, written, output), (inp + written, cached, written, output)}:
            digest = hashlib.sha1(json.dumps(four).encode()).hexdigest()[:16]
            pairs += [(abs(at - when), own_id, other) for when, other in theirs.get(digest, ()) if abs(at - when) <= 60_000]
    used = set()  # one to one, the closest first
    for _, own_id, other in sorted(pairs):
        if own_id not in used and other not in used:
            used.update((own_id, other))
    conn.executemany("DELETE FROM events WHERE id=?", [
        (event_id,) for event_id, _, model, calls in added
        if calls and (event_id in used or event_id.startswith(whole_run) and model in models)])


def _session_id_from_path(path):
    m = SESSION_RE.search(Path(path).name)
    return m.group(1) if m else _base_rollout_id(path)


def ingest(conn, codex_root=None):
    """Ingest every Codex home on this machine."""
    results = [_ingest_root(conn, root) for root in _resolve_roots(codex_root)]
    total = {key: sum(r[key] for r in results) for key in ("files", "events", "sessions", "excluded")}
    if codex_root is None:
        total["events"] += _ingest_t3_samples(conn)
    if not meta_get(conn, "codex_gave_back_v1"):
        # Once: a log that was read before its session's added rows were taken back will not be read again.
        for (session,) in conn.execute(
                "SELECT DISTINCT session FROM events WHERE id >= 'codex:' AND id < 'codex;' AND calls>0 "
                "AND (id GLOB '*:t3:*' OR id GLOB '*:run:*')").fetchall():
            _give_back(conn, session)
        meta_set(conn, "codex_gave_back_v1", 1)
    meta_set(conn, "codex_excluded_dsbot", total["excluded"])
    return total


def _ingest_t3_samples(conn):
    """Calls whose usage Codex never logged (some 0.17x versions); T3 Code watched them live and kept only those."""
    events = []
    for path in [p for d in t3_userdata_dirs(HOME) for p in sorted(d.glob("usage/codex-samples/*/*.jsonl"))]:
        key = "codex_sample_v2:" + str(path)
        state = meta_json(conn, key) or {"offset": 0, "model": None}
        try:
            lines = LineScan(path, state)
        except OSError:
            continue
        if not lines.changed:
            continue
        model = None if lines.reset else state["model"]
        for raw in lines:
            obj = json_object(raw)
            if obj is None:
                continue
            payload = obj.get("payload")
            payload = payload if isinstance(payload, dict) else {}
            if obj.get("type") == "turn_context":
                model = _model_name(payload.get("model")) or model
            if obj.get("type") != "token_usage_record" or not payload.get("response_id"):
                continue
            with one_record(conn, "codex"):
                total_in, cached, written, output = _token_counts(payload.get("usage"))
                if not (total_in or output):
                    continue
                events.append(timed(make_event(
                    "codex:sample:" + _safe_id(name_of(payload["response_id"])), "codex", _safe_id(path.stem), "Codex",
                    "openai", model or "unknown", "turn", moment(obj.get("timestamp")),
                    _uncached(total_in, cached, written), cached, written, output,
                )))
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
            keys = [kind + str(path) for kind in ("codex_file_v6:", "codex_zst_v3:", "codex_bad_v2:")]
            keys.append(_seen_key(_family(conn, session), session, _base_rollout_id(path)))
            conn.executemany("DELETE FROM meta WHERE k=?", [(key,) for key in keys])

    total_events = 0
    seen_sessions = set()
    excluding = set(meta_json(conn, EXCLUDING) or ())  # by a run that was ended on the way
    extra_excluded = persisted_extra_excluded | excluding
    held = set()
    pace = Pace()
    limits = known_limits = meta_json(conn, plans.CODEX + str(root)) or []

    def keep():
        """What was learned beside the calls. It goes with them, or an end on the way would lose it: no file is read twice."""
        nonlocal known_limits
        if limits != known_limits:
            meta_set_json(conn, plans.CODEX + str(root), limits)
            known_limits = limits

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
                if meta_json(conn, "codex_zst_v3:" + str(path)) == sig:
                    continue
                lines = _read_zst_lines(path)
            else:
                known = meta_json(conn, "codex_file_v6:" + str(path))
                state = known or state
                lines = LineScan(path, state)
                if not lines.changed or known and session in excluding:  # that one was left where it says whose it is
                    continue
        except OSError:
            continue
        fallback_ms = int(st.st_mtime * 1000)
        base_id = _base_rollout_id(path)
        whole = is_zst or lines.reset or not state["offset"]  # read from the first line
        family = _family(conn, session)
        total = tuple(state["total"]) if state.get("total") else None  # None: no total seen in this file yet
        mine, others = None, set()
        # Responses whose token_count has not come, those that just had both, and a token_count whose record has not.
        waiting, paired, loose = dict(state.get("waiting") or {}), list(state.get("paired") or []), state.get("loose")
        claimed = []
        # Since a running total could not be read: what left `waiting` since, all of it counted from its record.
        lost = state.get("lost")
        # A fork's copies of its parent's records, and the records of turns that ended without a token_count.
        inherited, unpaired = dict(state.get("inherited") or {}), {}
        tier = state.get("tier")
        learned = False

        model = state.get("model")
        effort = state.get("effort")
        line_no = state.get("line") or 0
        events = []
        clock = _Clock(None if is_zst or lines.reset else state.get("clock"))

        def load():
            nonlocal mine, others
            if mine is None:
                mine, others = _counted(conn, family, _seen_key(family, session, base_id))
                if whole:
                    mine = set()

        def event(seq, at, used, model, effort, tier, duration_ms, ttft_ms):
            base_model = model or "unknown"
            raw_m = request_text(base_model, effort if model else "", tier or "")
            return make_event(
                "codex:%s:%s:%s" % (session, base_id, seq), "codex", session, "Codex", "openai", base_model, "turn",
                iso_ms(at) or fallback_ms, _uncached(*used[:3]), used[1], used[2], used[3],
                raw_model=raw_m, fingerprint=base_model, duration_ms=duration_ms, ttft_ms=ttft_ms)
        skip_session = False

        damage = []
        for raw in _wanted(lines, damage, clock):
            idx = line_no
            line_no += 1
            if raw is None:
                continue
            obj = json_object(raw)
            if obj is None:
                continue
            typ = obj.get("type")
            payload = obj.get("payload")
            payload = payload if isinstance(payload, dict) else {}
            if typ == "session_meta":
                meta_obj = payload.get("meta")
                meta_obj = meta_obj if isinstance(meta_obj, dict) else {}
                given = payload.get("model") or meta_obj.get("model")
                model = _model_name(given) if given else model
                cwd = text_of(payload.get("cwd")) or text_of(meta_obj.get("cwd"))
                orig = (text_of(payload.get("originator")) or text_of(meta_obj.get("originator"))).strip().lower()
                if orig == "ds-bot" or is_dsbot_temp_dir(cwd):
                    skip_session = True
                    extra_excluded.add(session)
                    break
                if cwd:
                    upsert_sessions(conn, [("codex", session, "", cwd)])
                # A fork's file begins with a copy of its parent's calls, and of the session_meta of those before it.
                forked_from = payload.get("forked_from_id") or meta_obj.get("forked_from_id")
                for other in (payload.get("id") if idx else None, forked_from):
                    if isinstance(other, str) and _ID.fullmatch(other) and other != session:
                        family = _join(conn, session, other)
                continue
            if typ == "turn_context":
                given = payload.get("model") or payload.get("model_id")
                model = _model_name(given) if given else model
                eff = str(payload.get("effort") or payload.get("reasoning_effort") or "").strip()
                if eff:
                    effort = eff if _EFFORT.fullmatch(eff) else None
                continue
            if typ == "event_msg" and payload.get("type") == "thread_settings_applied":
                settings = payload.get("thread_settings")
                asked = settings.get("service_tier") if isinstance(settings, dict) else None
                tier = _TIERS.get(asked) if isinstance(asked, str) else None
                continue
            if typ == "event_msg" and payload.get("type") == "task_started":
                # A token_count and a record are of one response only within a turn.
                unpaired.update(waiting)
                if lost:
                    lost = [sum(four) for four in zip(lost, *(call[0] for call in waiting.values()))]
                waiting, inherited, loose = {}, {}, None
                continue
            if typ in ("token_usage_record", "compacted"):
                # One response. The token_count that follows counts it; the request that compacts the context, and a
                # turn that was broken off, get none, and are counted from this.
                response = used = None
                with one_record(conn, "codex"):
                    record = payload
                    if typ == "compacted":
                        record = nested(payload.get("latest_token_usage_record"))
                        if record.get("response_id") != payload.get("compaction_response_id"):
                            continue  # the last call before, reported already
                    moment(obj.get("timestamp"))  # the call's time, if it is counted from this line
                    response, used = name_of(record.get("response_id")), _token_counts(record.get("usage"))
                if not response or not used or not any(used):
                    continue
                response = _safe_id(response)
                if response in paired:
                    continue
                if used == loose:  # its token_count came first
                    load()
                    mine.add((response,))
                    paired, loose, learned = paired + [response], None, True
                    continue
                if record.get("thread_id") not in (None, session):
                    # A parent's record copied into a fork: it only says which response the copied token_count is.
                    if typ != "compacted":
                        inherited[response] = [used, obj.get("timestamp")]
                    continue
                call = waiting.setdefault(response, [used, obj.get("timestamp"), model, effort, tier, None, None])
                if typ == "compacted":
                    call[5:] = clock.close(obj.get("timestamp"), used[3])
                continue
            if typ != "event_msg" or payload.get("type") != "token_count":
                continue
            left = payload.get("rate_limits")
            if isinstance(left, dict):
                limits = plans.keep_codex(limits, left, iso_ms(obj.get("timestamp")))
            reported = last = None
            sound = False
            with one_record(conn, "codex"):
                # The line's time, the running total and the call's own usage, checked in that order before any is used.
                # A bad usage leaves the total standing: the call is then worked out from it.
                moment(obj.get("timestamp"))
                info = nested(payload.get("info"))
                stated = info.get("total_token_usage")
                if stated is not None and stated != {}:  # an empty object states none either
                    reported = tuple(_token_counts(stated))
                sound = True
                if reported and info.get("last_token_usage"):
                    last = _token_counts(info["last_token_usage"])
            if not reported:
                if not sound:
                    lost = lost or [0, 0, 0, 0]
                continue
            # The running total starts again from zero in long threads, and a fork's starts at its parent's: the
            # size of a call is `last_token_usage`.
            before, total = total, reported
            if total == (before or (0, 0, 0, 0)):
                continue  # written once more
            load()
            if last:
                used = last
            else:
                if before is None:  # a resumed file: go on from where the session had come to
                    before = max((k for k in others if len(k) == 4 and all(a <= b for a, b in zip(k, total))),
                                 key=sum, default=(0, 0, 0, 0))
                grew = [now - was for now, was in zip(total, before)]
                used = grew if min(grew) >= 0 else total
                if lost:
                    # The total has also grown by the calls whose line was lost. Those with a record that still waits are
                    # counted from it: they come off, and none of them is this line's.
                    for took in [lost] + [call[0] for call in waiting.values()]:
                        used = [max(0, grown - counted) for grown, counted in zip(used, took)]
                    unpaired.update(waiting)
                    waiting = {}
            lost = None
            if not any(used):
                continue
            # The record written before this line says which response it is, and when that was.
            response = next((r for r in reversed(list(waiting)) if waiting[r][0] == used), None)
            at, its_tier = obj.get("timestamp"), tier
            if response:
                call = waiting.pop(response)
                at, its_tier = call[1] or at, call[4]
                mine.discard((response,))
                paired, loose = paired + [response], None
                claimed.append(response)  # if it was counted from its record, this takes its place
            else:
                response = next((r for r in reversed(list(inherited)) if inherited[r][0] == used), None)
                if response:
                    at, loose = inherited.pop(response)[1] or at, None
                else:
                    loose = used
            ordinal = obj.get("ordinal")
            seq_part = str(ordinal) if isinstance(ordinal, int) else ("line" + str(idx))
            duration_ms, ttft_ms = clock.close(obj.get("timestamp"), used[3])
            if ((response,) in others or (response,) in mine) if response else total in others:
                continue  # copied from another file of this session, or from a session of its family
            mine.add(total)
            if response:
                mine.add((response,))
            events.append(event(seq_part, at, used, model, effort, its_tier, duration_ms, ttft_ms))

        unpaired.update(waiting)
        if unpaired and not damage and not skip_session:
            load()
            # Another copy of this file may have counted the response already, from its token_count.
            stored = set(map(tuple, meta_json(conn, _seen_key(family, session, base_id)) or ()))
            for response, (used, at, its_model, its_effort, its_tier, duration_ms, ttft_ms) in unpaired.items():
                if (response,) not in mine and (response,) not in others and (response,) not in stored:
                    mine.add((response,))
                    events.append(event(response, at, used, its_model, its_effort, its_tier, duration_ms, ttft_ms))

        if damage:
            # Damaged or half-written archive: try again next time. A later file of the session may repeat its calls,
            # so those wait for it, to leave them under this file's ids, but not for more than a day.
            since = (meta_json(conn, "codex_bad_v2:" + str(path)) or [time.time()])[0]
            meta_set_json(conn, "codex_bad_v2:" + str(path), [since, _stat_mark(st)])
            if time.time() - since < 86_400:
                held.add(session)
            continue
        if skip_session:
            conn.execute("DELETE FROM events WHERE source='codex' AND session=?", (session,))
            conn.execute("DELETE FROM sessions WHERE source='codex' AND id=?", (session,))
        else:
            insert_events(conn, events)
            conn.executemany("DELETE FROM events WHERE id=?",
                             [("codex:%s:%s:%s" % (session, base_id, response),) for response in claimed])
            total_events += len(events)
            if events:
                seen_sessions.add(session)
                _give_back(conn, session)  # in the transaction that records how far the file has been read
            key_of_file = _seen_key(family, session, base_id)
            kept = set(map(tuple, meta_json(conn, key_of_file) or ()))
            if whole and not kept:
                # The first time this reader meets the file: what an earlier one counted wrongly in it goes. Not later,
                # when a shorter copy elsewhere must not take away what the whole one has (a rewritten log is dropped
                # above).
                prefix = "codex:%s:%s:" % (session, base_id)
                ids = {event[0] for event in events}
                conn.executemany("DELETE FROM events WHERE id=?", [(row[0],) for row in conn.execute(
                    "SELECT id FROM events WHERE source='codex' AND session=? AND substr(id, 1, ?)=?",
                    (session, len(prefix), prefix)) if row[0] not in ids])
            if events or whole or learned:
                meta_set_json(conn, key_of_file, list(kept | (mine or set())))
        if is_zst:
            meta_set_json(conn, "codex_zst_v3:" + str(path), sig)
        else:
            if lost:  # what is not carried over has been counted from its record all the same
                lost = [sum(four) for four in zip(lost, *(call[0] for call in list(waiting.values())[:-8]))]
            meta_set_json(conn, "codex_file_v6:" + str(path), dict(
                lines.mark, line=line_no, model=model, effort=effort, clock=clock.state, total=total, loose=loose,
                tier=tier, lost=lost, paired=paired[-8:], waiting=dict(list(waiting.items())[-8:]),
                inherited=dict(list(inherited.items())[-8:])))

        if pace.due(events):
            keep()
            if extra_excluded != persisted_extra_excluded | excluding:
                excluding = set(extra_excluded)
                meta_set_json(conn, EXCLUDING, sorted(excluding))
            conn.commit()

    keep()
    meta_set_json(conn, "codex_extra_excluded_v1", sorted(extra_excluded))
    conn.execute("DELETE FROM meta WHERE k=?", (EXCLUDING,))
    excluded_total = len(excluded_sessions | extra_excluded)
    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": excluded_total,
    }
