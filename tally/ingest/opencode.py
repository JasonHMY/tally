"""OpenCode, Kilo CLI and MiCode ingestors: the OpenCode database (and OpenCode's older JSON storage).

One row per model reply: `message` (+ `part`) in released OpenCode 1.x and its forks, `session_message` in 2.x, which
also records what compaction used. Both tables are read and a reply in both is one reply. Checked against the source of
sst/opencode (v1.19.6 and dev), Kilo-Org/kilocode and XiaomiMiMo/MiMo-Code.
"""

import hashlib
import json
import os
import sqlite3
import traceback
from pathlib import Path

from ..config import HOME
from ..db import (
    MAX_TIME_MS,
    insert_events,
    make_event,
    meta_get,
    meta_json,
    meta_set,
    meta_set_json,
    readonly_sqlite,
    upsert_sessions,
)
from .utils import (
    BAD_ROW,
    beyond,
    dedupe_paths,
    env_paths,
    file_signature,
    is_dsbot_temp_dir,
    iso_ms,
    number,
    platform_data_candidates,
    read_json,
)

OPENCODE_CANDIDATES = (
    HOME / ".local/share/opencode/opencode.db",
)

# source id -> label, name of the data folder and database, variable for another database, variables for other folders
_FLAVORS = {
    "opencode": ("OpenCode", "opencode", "OPENCODE_DB", ("OPENCODE_DATA_DIR",)),
    "kilo_cli": ("Kilo CLI", "kilo", "KILO_DB", ("TALLY_KILO_CLI_DIR",)),
    "micode": ("MiCode", "mimocode", "MIMOCODE_DB", ("TALLY_MICODE_DIR",)),
}


def _candidate_data_dirs(source="opencode"):
    _label, app, _db_env, dir_envs = _FLAVORS[source]
    dirs = []
    for var in dir_envs:
        dirs.extend(env_paths(var))
    if source == "micode":
        dirs.extend(p / "data" for p in env_paths("MIMOCODE_HOME"))
    dirs.extend(platform_data_candidates(app, HOME))
    return dedupe_paths(dirs)


def _candidate_dbs(source="opencode"):
    """Every database of the tool: each release channel keeps its own (`<app>-<channel>.db`)."""
    _label, app, db_env, _dirs = _FLAVORS[source]
    if source == "opencode":
        only = (os.environ.get("TALLY_OPENCODE_DB") or "").strip()
        if only:
            return [Path(only).expanduser()]
    dirs = _candidate_data_dirs(source)
    out = []
    moved = (os.environ.get(db_env) or "").strip()
    if moved and moved != ":memory:":
        path = Path(moved).expanduser()
        out.extend([path] if path.is_absolute() else [d / path for d in dirs])
    for d in dirs:
        out.append(d / (app + ".db"))
        out.extend(sorted(d.glob(app + "-*.db")))
    return dedupe_paths(out)


def _candidate_storage_dirs():
    return dedupe_paths(d / "storage/message" for d in _candidate_data_dirs())


def _source_meta(source):
    paths = (lambda: _candidate_dbs() + _candidate_storage_dirs()) if source == "opencode" else (
        lambda: _candidate_dbs(source)
    )
    return {
        "id": source,
        "label": _FLAVORS[source][0],
        "paths_fn": paths,
        "missing": "无本地日志",
        "missing_en": "No local logs found",
        "meta_excluded_key": source + "_excluded_dsbot",
        "checked": "code",
    }


SOURCE_META = [_source_meta(source) for source in _FLAVORS]


def _resolve_storage_dir(storage_dir=None):
    if storage_dir is not None:
        p = Path(storage_dir).expanduser()
        msg_dir = p if p.name == "message" else (p / "message" if (p / "message").is_dir() else p / "storage/message")
        return msg_dir if msg_dir.is_dir() else None
    for cand in _candidate_storage_dirs():
        if cand.is_dir():
            return cand
    return None


def _ingest_json_storage(conn, msg_root):
    """Ingest legacy OpenCode JSON storage (`storage/message/<sid>/*.json`)."""
    storage_root = msg_root.parent
    sess_root = storage_root / "session"
    sess_meta = {}
    excluded_sessions = set()
    if sess_root.is_dir():
        for sf in sess_root.rglob("*.json"):
            try:
                sobj = read_json(sf)
            except (OSError, ValueError):
                continue
            if not isinstance(sobj, dict):
                continue
            sid = str(sobj.get("id") or sf.stem)
            directory = str(sobj.get("directory") or sobj.get("cwd") or "")
            if is_dsbot_temp_dir(directory):
                excluded_sessions.add(sid)
                continue
            sess_meta[sid] = directory

    msg_files = sorted(p for p in msg_root.rglob("*.json") if p.is_file())
    if not msg_files:
        meta_set(conn, "opencode_excluded_dsbot", len(excluded_sessions))
        return {"files": 0, "events": 0, "sessions": 0, "excluded": len(excluded_sessions)}

    total_events = 0
    seen_sessions = set()
    for mf in msg_files:
        try:
            sig = file_signature(mf)
        except OSError:
            continue
        meta_key = "opencode_json_v2:" + str(mf)
        if meta_json(conn, meta_key) == sig:
            continue
        try:
            obj = read_json(mf)
        except (OSError, ValueError):
            continue
        if obj is None:  # over the size limit
            continue
        if not isinstance(obj, dict) or (obj.get("role") or obj.get("type") or "").lower() != "assistant":
            meta_set_json(conn, meta_key, sig)
            continue
        sid = str(obj.get("sessionID") or obj.get("sessionId") or mf.parent.name)
        if sid in excluded_sessions:
            meta_set_json(conn, meta_key, sig)
            continue
        tokens = obj.get("tokens")
        if not isinstance(tokens, dict):
            meta_set_json(conn, meta_key, sig)
            continue
        try:
            input_tokens, cache_read, cache_write, output = _tokens(tokens)
        except BAD_ROW:
            meta_set_json(conn, meta_key, sig)
            continue
        if not (input_tokens or cache_read or cache_write or output):
            meta_set_json(conn, meta_key, sig)
            continue
        model_id = str(obj.get("modelID") or "").strip()
        provider = str(obj.get("providerID") or "").strip()
        if not model_id:
            p2, m2 = _parse_model_obj(obj.get("model"))
            provider = provider or p2
            model_id = m2
        time_obj = obj.get("time") if isinstance(obj.get("time"), dict) else {}
        ts_ms = iso_ms(time_obj.get("created") or obj.get("time_created"))
        completed_ms = iso_ms(time_obj.get("completed") or time_obj.get("streamed"))
        first_tok_ms = iso_ms(time_obj.get("firstToken"))
        dur_ms = (completed_ms - ts_ms) if (ts_ms and completed_ms and completed_ms > ts_ms) else None
        ttft_ms = (first_tok_ms - ts_ms) if (ts_ms and first_tok_ms and first_tok_ms > ts_ms) else None
        mid = str(obj.get("id") or mf.stem)
        # One message has one id, the database's. Tally up to 2.4 gave a message read from a file another.
        conn.execute("DELETE FROM events WHERE id=?", ("opencode:json:%s" % mid,))
        insert_events(conn, [
            make_event(
                "opencode:msg:%s" % mid,
                "opencode",
                sid,
                "OpenCode",
                provider or "opencode",
                model_id or "unknown",
                "turn",
                ts_ms,
                input_tokens,
                cache_read,
                cache_write,
                output,
                reported_cost=_cost(obj),
                duration_ms=dur_ms,
                ttft_ms=ttft_ms,
            )
        ])
        # No title: the older storage does not show whether a title is the first message.
        upsert_sessions(conn, [("opencode", sid, "", sess_meta.get(sid, ""))])
        meta_set_json(conn, meta_key, sig)
        total_events += 1
        seen_sessions.add(sid)

    meta_set(conn, "opencode_excluded_dsbot", len(excluded_sessions))
    return {
        "files": len(msg_files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": len(excluded_sessions),
    }


def _parse_model_obj(raw):
    provider, model_id = "opencode", "unknown"
    obj = raw
    if isinstance(raw, str):
        try:
            obj = json.loads(raw or "{}")
        except ValueError:
            obj = {}
    if isinstance(obj, dict):
        provider = obj.get("providerID") or obj.get("provider") or provider
        # OpenCode session_v2 & assistant session_message use `id`; user metadata uses `modelID`.
        model_id = obj.get("id") or obj.get("modelID") or model_id
    return provider, model_id


def _tokens(tokens):
    """(input, cache_read, cache_write, output) of a `tokens` object, from a JSON file or a database alike.

    Its parts do not overlap today. A declared total of just input and output shows an input that holds the cache too.
    """
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    input_tokens = number(tokens.get("input"))
    cache_read = number(cache.get("read"))
    cache_write = number(cache.get("write"))
    output = number(tokens.get("output")) + number(tokens.get("reasoning"))
    if cache_read + cache_write and number(tokens.get("total")) == input_tokens + output:
        input_tokens = max(0, input_tokens - cache_read - cache_write)
    return input_tokens, cache_read, cache_write, output


def _cost(data):
    try:
        cost = float(data.get("cost") or 0)
    except (TypeError, ValueError):
        return None
    return cost if cost > 0 else None


def _message_event(source, row, valid_sessions, steps=None):
    """(event, when the reply was created) or None."""
    sid = row["session_id"]
    try:
        data = json.loads(row["data"] or "{}")
    except ValueError:
        return None
    kind = row["type"] or (data.get("role") or data.get("type") or "").lower()
    if kind and kind not in ("assistant", "compaction"):
        return None
    tokens = data.get("tokens")
    if not isinstance(tokens, dict):
        return None
    # A reply that took several steps keeps only the last step's numbers: add up the steps.
    input_tokens, cache_read, cache_write, output, several = steps or (*_tokens(tokens), False)
    if not (input_tokens or cache_read or cache_write or output):
        return None
    provider, model_id = _parse_model_obj(data.get("model"))
    if model_id == "unknown" and data.get("modelID"):
        model_id = str(data.get("modelID")).strip()
        provider = str(data.get("providerID") or provider).strip() or provider
    if model_id == "unknown" and sid in valid_sessions:
        provider, model_id = _parse_model_obj(valid_sessions[sid]["model"])
    time_obj = data.get("time") if isinstance(data.get("time"), dict) else {}
    ts_ms = iso_ms(time_obj.get("created") or row["time_created"])
    completed_ms = iso_ms(time_obj.get("completed") or time_obj.get("streamed"))
    first_tok_ms = iso_ms(time_obj.get("firstToken"))
    dur_ms = (completed_ms - ts_ms) if (ts_ms and completed_ms and completed_ms > ts_ms) else None
    ttft_ms = (first_tok_ms - ts_ms) if (ts_ms and first_tok_ms and first_tok_ms > ts_ms) else None
    event = make_event(
        "%s:msg:%s" % (source, row["id"]),
        source,
        sid,
        _FLAVORS[source][0],
        provider,
        model_id,
        "compaction" if kind == "compaction" else "session" if several else "turn",
        ts_ms,
        input_tokens,
        cache_read,
        cache_write,
        output,
        reported_cost=_cost(data),
        duration_ms=dur_ms,
        ttft_ms=ttft_ms,
    )
    return event, ts_ms


def _released_total(conn, source, sid):
    """What a session with a rest row counts in all: its total, where no record of it was kept."""
    if not conn.execute("SELECT 1 FROM events WHERE id=? AND calls<>0", ("%s:%s" % (source, sid),)).fetchone():
        return None
    return list(conn.execute(
        "SELECT SUM(input), SUM(cache_read), SUM(cache_write), SUM(output) FROM events "
        "WHERE source=? AND session=? AND calls<>0", (source, sid)).fetchone())


def _originals_take_over(conn, events, copied, aside):
    """An original read after its copy takes the copy's place: same moment and numbers, another id."""
    waiting = {}
    for copy in copied:
        row = conn.execute(
            "SELECT time, input, cache_read, output, session FROM events WHERE id=? AND calls<>0", (copy,)).fetchone()
        if row:
            waiting.setdefault(tuple(row)[:4], []).append((copy, row["session"]))
    for event in events:
        found = waiting.get((event[_TIME], event[_INPUT], event[_CACHED], event[_OUTPUT]))
        if found and event[_ID] not in copied:
            copy, session = found.pop()
            aside[copy.split(":", 2)[2]] = (session, [event[i] for i in _NUMBERS])
            conn.execute("DELETE FROM events WHERE id=?", (copy,))
            copied.remove(copy)


def _add_the_rest(conn, source, row, aside, totals):
    """What a session's total holds beyond its replies, as one row. Replies that are gone from the database stay counted
    here, and `aside` ones are counted elsewhere (a fork's copies, imports): neither belongs to the rest."""
    sid = row["id"]
    total = [number(row[c]) for c in ("tokens_input", "tokens_cache_read", "tokens_cache_write")]
    total.append(number(row["tokens_output"]) + number(row["tokens_reasoning"]))
    own = "%s:%s" % (source, sid)
    if any(total):
        totals[sid] = total
    else:
        total = totals.get(sid)  # the tool may drop a total once it has the details: go on from the last one
        if not total:
            return None
    stored = conn.execute(
        "SELECT COALESCE(SUM(input), 0), COALESCE(SUM(cache_read), 0), COALESCE(SUM(cache_write), 0), "
        "COALESCE(SUM(output), 0) FROM events WHERE source=? AND session=? AND id<>? AND calls<>0", (source, sid, own)
    ).fetchone()
    others = [tokens for session, tokens in aside.values() if session == sid]
    rest = beyond(total, [sum(column) for column in zip(tuple(stored), *others)])
    if not any(rest):
        conn.execute("DELETE FROM events WHERE id=? AND calls<>0", (own,))
        return None
    provider, model_id = _parse_model_obj(row["model"])
    event = make_event(
        own, source, sid, _FLAVORS[source][0], provider, model_id, "session", iso_ms(row["time_created"]), *rest)
    insert_events(conn, [event])
    return event


def _columns(src, table):
    return {r[1] for r in src.execute("PRAGMA table_info(%s)" % table)}


def _read_sessions(src, tables):
    """session id -> its row, from `session` and (where both exist, preferred) `session_v2`."""
    wanted = ("title", "title_source", "directory", "model", "tokens_input", "tokens_output", "tokens_reasoning",
              "tokens_cache_read", "tokens_cache_write", "time_created")
    sessions = {}
    for table in ("session", "session_v2"):
        cols = _columns(src, table) if table in tables else set()
        if "id" not in cols:
            continue
        # Only session_v2 totals stand in for missing replies.
        names = [c if c in cols and (table == "session_v2" or not c.startswith("tokens_")) else "NULL AS " + c
                 for c in wanted]
        for row in src.execute("SELECT id, %s FROM %s" % (", ".join(names), table)):
            sessions[row["id"]] = row
    return sessions


def _read_replies(src, tables, marks):
    """Rows of both message tables, for every session that changed since `marks`, and the marks as they are now.

    Compared session by session: a late correction of an old session is older than the newest change of another.
    """
    usable = {t: cols for t, cols in ((t, _columns(src, t)) for t in ("message", "session_message") if t in tables)
              if {"id", "session_id", "data"} <= cols}
    now, changed = {}, set()
    for table, cols in usable.items():
        summed = "SUM(time_updated % 1000000007)" if "time_updated" in cols else "NULL"
        sql = "SELECT session_id, COUNT(*), MAX(rowid), %s FROM %s GROUP BY session_id" % (summed, table)
        now[table] = {str(r[0]): list(r[1:]) for r in src.execute(sql)}
        before = marks.get(table) or {}
        changed |= {sid for sid, mark in now[table].items() if mark[2] is None or mark != before.get(sid)}

    rows, changed = {}, sorted(changed)
    for table, cols in usable.items():
        data = "data"
        if table == "session_message":
            # The text of a reply can be large and holds nothing that is counted.
            data = ("CASE WHEN json_valid(data) THEN "
                    "json_remove(data, '$.content', '$.summary', '$.snapshot', '$.recent') ELSE data END AS data")
        sql = "SELECT id, session_id, %s, %s AS type, %s FROM %s WHERE session_id IN (%%s)" % (
            "time_created" if "time_created" in cols else "0 AS time_created",
            "type" if table == "session_message" else "''",
            data,
            table,
        )
        if table == "session_message":
            sql += " AND type IN ('assistant', 'compaction')"
        for start in range(0, len(changed), 500):
            chunk = changed[start:start + 500]
            for row in src.execute(sql % ",".join("?" * len(chunk)), chunk):
                rows.setdefault(row["id"], []).append(row)
    return rows, now, set(changed)


def _step_sums(src, tables, ids):
    """message id -> the added up tokens of a reply made of several steps, and whether several calls are in them.

    A step is one call of the model: session/processor.ts writes one `step-finish` for each (v1.19.6; Kilo 79a7a12,
    MiCode ab82c93 alike). Several calls are in the numbers where two or more steps say how long their prompt was: with
    one such step they are that call's.
    """
    if "part" not in tables or not {"message_id", "data"} <= _columns(src, "part"):
        return {}
    sums = {}
    ids = list(ids)
    fields = ("input", "cache.read", "cache.write", "output", "reasoning")
    select = ", ".join("SUM(COALESCE(json_extract(data, '$.tokens.%s'), 0))" % f for f in fields)
    # and how many steps say how long their prompt was
    select += ", SUM((%s) > 0)" % "+".join("COALESCE(json_extract(data, '$.tokens.%s'), 0)" % f for f in fields[:3])
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for row in src.execute(
            "SELECT message_id, %s FROM part WHERE message_id IN (%s) AND "
            "CASE WHEN json_valid(data) THEN json_extract(data, '$.type') = 'step-finish' END "
            "GROUP BY message_id HAVING COUNT(*) > 1" % (select, ",".join("?" * len(chunk))),
            chunk,
        ):
            try:
                inp, cr, cw, out, reasoning, prompts = (number(v) for v in row[1:])
            except BAD_ROW:
                continue
            sums[row[0]] = (inp, cr, cw, out + reasoning, prompts > 1)
    return sums


def _spawned(src, tables, ids):
    """message id -> (what its steps cost, the sessions its `task` parts name), for a reply that started sub-agents.
    The cost is None where not every step says one."""
    if "part" not in tables or not {"message_id", "data"} <= _columns(src, "part"):
        return {}
    steps, started = {}, {}
    ids = list(ids)
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for mid, part, cost, child in src.execute(
            "SELECT message_id, json_extract(data, '$.type'), json_extract(data, '$.cost'), "
            "json_extract(data, '$.state.metadata.sessionId') FROM part WHERE message_id IN (%s) AND "
            "CASE WHEN json_valid(data) THEN json_extract(data, '$.type') = 'step-finish' OR "
            "(json_extract(data, '$.type') = 'tool' AND json_extract(data, '$.tool') = 'task') END"
            % ",".join("?" * len(chunk)), chunk,
        ):
            if part == "step-finish":
                steps.setdefault(mid, []).append(cost)
            elif isinstance(child, str):
                started.setdefault(mid, set()).add(child)

    def total(costs):
        return sum(costs) if costs and all(type(c) in (int, float) and c >= 0 for c in costs) else None

    return {mid: (total(steps.get(mid)), sorted(children)) for mid, children in started.items()}


def _settle_costs(conn, source, links):
    """Take off each Kilo CLI reply what is counted of its sub-agents, as it stands now.

    Kilo adds what a sub-agent cost to the `cost` of the reply that started it (kilocode/session/cost-propagation.ts,
    from v7.2.26 on; the tokens stay the sub-agent's alone), and the sub-agent's own replies are counted as well. So a
    reply is paid its `cost` less what is counted of the sub-agents it ran, never less than its own steps cost. What a
    sub-agent did for it is what that session holds from this reply on, up to the next one that resumes it.

    links: message id -> [session, time, what its `cost` says, what its steps cost, [sub-agent sessions]]
    """
    of, resumed = {}, {}
    for mid, (session, at, _, _, children) in links.items():
        of.setdefault(session, []).append(mid)
        for child in children:
            resumed.setdefault(child, []).append(at)
    under = {}  # message id -> what is counted of its sub-agents, and theirs

    def settle(mid):
        if mid in under:
            return under[mid]
        under[mid] = 0  # against a ring
        _, at, said, own, children = links[mid]
        below = 0
        for child in children:
            until = min((t for t in resumed[child] if t > at), default=MAX_TIME_MS)
            replies = {"%s:msg:%s" % (source, m): m for m in of.get(child, ()) if at <= links[m][1] < until}
            for event_id, m in replies.items():
                below += settle(m)  # first: what its own row is left with depends on it
            below += sum(cost or 0 for _, cost in conn.execute(
                "SELECT id, reported_cost FROM events WHERE source=? AND session=? AND calls<>0 AND time>=? AND time<? "
                "ORDER BY id", (source, child, at, until)))
        if said is not None and own is not None and said - own > 1e-9:
            take = min(said - own, below)
            left = said if not take else round(said - take, 10) if said - own - take > 1e-9 else own or None
            conn.execute(
                "UPDATE events SET reported_cost=?, dirty=1 WHERE id=? AND calls<>0 AND reported_cost IS NOT ?",
                (left, "%s:msg:%s" % (source, mid), left))
        under[mid] = below
        return below

    for mid in sorted(links):
        settle(mid)


def _imports(src, tables):
    """(message ids, session -> time) that MiCode copied in from other tools: those tools count them.

    Limit: MiCode's own data merge drops this record, so what was imported before it counts here as well.
    """
    ids, until = set(), {}
    if "external_import" not in tables:
        return ids, until
    for row in src.execute("SELECT session_id, time_imported, message_ids FROM external_import"):
        try:
            listed = json.loads(row["message_ids"] or "[]")
        except ValueError:
            listed = []
        if listed:
            ids.update(listed)
        else:
            until[row["session_id"]] = row["time_imported"] or 0
    return ids, until


def _told_by_the_user(src, tables, sid, title):
    """Whether a title is taken from what was typed: `run --title ""` cuts the message, a goal becomes the title."""
    start = " ".join(title.rstrip(".\u2026").split()).lstrip('"')
    if not start:
        return False
    texts = []  # (text, whether the user's own; a synthetic one may only hold it)
    if "part" in tables and "message" in tables:
        texts.extend((r[0], True) for r in src.execute(
            "SELECT substr(json_extract(p.data, '$.text'), 1, 2000) FROM message m JOIN part p ON p.message_id=m.id "
            "WHERE m.session_id=? AND CASE WHEN json_valid(m.data) AND json_valid(p.data) THEN "
            "json_extract(m.data, '$.role')='user' AND json_extract(p.data, '$.type')='text' END", (sid,)))
    if "session_message" in tables:
        texts.extend((r[0], r[1] == "user") for r in src.execute(
            "SELECT substr(json_extract(data, '$.text'), 1, 2000), type FROM session_message WHERE session_id=? "
            "AND type IN ('user', 'synthetic') AND json_valid(data)", (sid,)))
    for text, own in texts:
        text = " ".join(str(text or "").split()).lstrip('"')
        if text.startswith(start) if own else start in text:
            return True
    return False


def _titles(src, tables, source, sessions, changed, seen):
    """session id -> its title, if somebody or a model wrote it. `seen` remembers the answer for each."""
    # Kilo CLI and MiCode name a session they imported after its first message, and MiCode forgets which were imported.
    if source != "opencode":
        return {}
    out = {}
    for sid, row in sessions.items():
        title = "" if row["title_source"] == "fallback" else str(row["title"] or "")
        if not title:
            continue
        mark = hashlib.blake2b(title.encode("utf-8", "replace"), digest_size=8).hexdigest()
        if sid in changed or (seen.get(sid) or [None])[0] != mark:
            seen[sid] = [mark, not _told_by_the_user(src, tables, sid, title)]
        if seen[sid][1]:
            out[sid] = title
    return out


# Raised when what was read before is to be read once more.
_RULES = 3
# Columns of a `make_event` row.
_ID, _SESSION, _TIME, _INPUT, _CACHED, _OUTPUT, _COST = 0, 2, 9, 10, 11, 14, 15
_NUMBERS = (10, 11, 12, 14)  # input, cache_read, cache_write, output


def _ingest_db(conn, source, path):
    """Read what changed in one database. Returns (events, sessions) read now."""
    key = "%s_db_v4:%s" % (source, path.resolve())
    state = meta_json(conn, key) or {}
    sig = file_signature(path)
    # Once: every reply is read again, by today's rules (the kind of one made of several steps, Kilo's costs). All else
    # that is kept here stays.
    again = state.get("rules") != _RULES
    if state.get("sig") == sig and not again:
        return [], set()

    src = readonly_sqlite(path, timeout=5)
    try:
        tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        sessions = _read_sessions(src, tables)
        replies, marks, changed = _read_replies(src, tables, {} if again else state.get("marks") or {})
        steps = _step_sums(src, tables, [i for i, rows in replies.items() if any(not r["type"] for r in rows)])
        imported, imported_until = _imports(src, tables)
        spawned = _spawned(src, tables, replies) if source == "kilo_cli" else {}
        links = state.get("links") or {}  # Kilo CLI's replies that started sub-agents, see _settle_costs

        valid_sessions, excluded = {}, set()
        for sid, row in sessions.items():
            if is_dsbot_temp_dir(row["directory"] or ""):
                excluded.add(sid)
            else:
                valid_sessions[sid] = row

        events, copies, not_counted, twins = [], [], [], []
        copied = set(state.get("copied") or ())  # copies that count, as long as their original is not seen
        aside = state.get("aside") or {}  # message id -> (session, tokens) of replies that count somewhere else
        for msg_id, rows in replies.items():
            found = None
            # The 2.x record first; the 1.x one says it where that has no numbers.
            for row in sorted(rows, key=lambda r: not r["type"]):
                if row["session_id"] not in excluded:
                    try:
                        found = _message_event(source, row, valid_sessions, None if row["type"] else steps.get(msg_id))
                    except BAD_ROW:
                        continue
                if found:
                    break
            sid = rows[0]["session_id"]
            links.pop(msg_id, None)
            if msg_id in spawned:
                own, children = spawned[msg_id]
                # A 2.x record says its own cost alone.
                said = found[0][_COST] if found and not row["type"] else None
                links[msg_id] = [sid, found[1] if found else iso_ms(rows[0]["time_created"]) or 0, said, own, children]
            aside.pop(msg_id, None)
            if not found or msg_id in imported or found[1] < imported_until.get(sid, 0):
                not_counted.append("%s:msg:%s" % (source, msg_id))
                if found:
                    aside[msg_id] = (sid, [found[0][i] for i in _NUMBERS])
                continue
            if source == "opencode":
                twins.append(("opencode:json:%s" % msg_id,))  # the same message, read from a file before
            born = iso_ms(valid_sessions[sid]["time_created"]) if sid in valid_sessions else None
            (copies if born and found[1] < born else events).append(found[0])

        conn.executemany("DELETE FROM events WHERE id=?", [(i,) for i in not_counted] + twins)
        for sid in excluded:
            conn.execute("DELETE FROM events WHERE source=? AND session=?", (source, sid))
            conn.execute("DELETE FROM sessions WHERE source=? AND id=?", (source, sid))
        totals = state.get("totals") or {}
        for sid in valid_sessions.keys() - totals.keys():
            before = _released_total(conn, source, sid)
            if before:
                totals[sid] = before
        insert_events(conn, events)
        _originals_take_over(conn, events, copied, aside)
        # A forked session starts with copies of replies, under new ids but with the same moment and numbers.
        for event in sorted(copies, key=lambda e: (e[_TIME], e[_ID])):
            twin = conn.execute(
                "SELECT 1 FROM events WHERE time=? AND source=? AND input=? AND cache_read=? AND output=? AND id<>?"
                " AND calls<>0 LIMIT 1",
                (event[_TIME], source, event[_INPUT], event[_CACHED], event[_OUTPUT], event[_ID]),
            ).fetchone()
            if twin:
                copied.discard(event[_ID])
                conn.execute("DELETE FROM events WHERE id=?", (event[_ID],))
                aside[event[_ID].split(":", 2)[2]] = (event[_SESSION], [event[i] for i in _NUMBERS])
            else:
                copied.add(event[_ID])
                insert_events(conn, [event])
                events.append(event)

        for row in valid_sessions.values():
            try:
                total = _add_the_rest(conn, source, row, aside, totals)
            except BAD_ROW:
                continue
            if total:
                events.append(total)
        _settle_costs(conn, source, links)
        told = state.get("titles") or {}
        titles = _titles(src, tables, source, valid_sessions, changed, told)
    finally:
        src.close()

    upsert_sessions(conn, [
        (source, sid, titles.get(sid, ""), row["directory"] or "")
        for sid, row in valid_sessions.items()
    ])
    meta_set_json(conn, key, {"sig": sig, "marks": marks, "aside": aside, "copied": sorted(copied), "totals": totals,
                              "titles": told, "excluded": len(excluded), "rules": _RULES,
                              "links": links})
    return events, {e[_SESSION] for e in events}


def _ingest_dbs(conn, source, paths):
    totals = {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    sessions = set()
    for path in paths:
        if _whose(conn, path) not in (source, None):
            continue
        try:
            events, seen = _ingest_db(conn, source, path)
        except (OSError, sqlite3.Error):
            traceback.print_exc()
            totals["error"] = True
            continue
        totals["files"] += 1
        totals["events"] += len(events)
        sessions |= seen
        totals["excluded"] += (meta_json(conn, "%s_db_v4:%s" % (source, path.resolve())) or {}).get("excluded", 0)
    totals["sessions"] = len(sessions)
    if meta_get(conn, source + "_excluded_dsbot") != str(totals["excluded"]):
        meta_set(conn, source + "_excluded_dsbot", totals["excluded"])
    return totals


def _databases(source, db_path):
    paths = [Path(db_path).expanduser()] if db_path else _candidate_dbs(source)
    return [p for p in paths if p.is_file()]


def _whose(conn, path):
    """The one tool that reads a database several of them name: the one that has, else the one it is named after."""
    real = path.resolve()
    listed = [s for s in _FLAVORS if any(p.is_file() and p.resolve() == real for p in _candidate_dbs(s))]
    for wanted in (
        lambda s: meta_get(conn, "%s_db_v4:%s" % (s, real)) or meta_get(conn, "%s_db_v3:%s" % (s, real)),
        lambda s: real.name.startswith(_FLAVORS[s][1]),
    ):
        found = [s for s in listed if wanted(s)]
        if found:
            return found[0]
    return listed[0] if listed else None


def ingest(conn, db_path=None, storage_dir=None):
    """Ingest OpenCode's databases, or its legacy JSON storage where there is none.

    What OpenCode deletes later stays counted: only a reply that no longer has numbers is taken back.
    """
    paths = [] if storage_dir is not None and db_path is None else _databases("opencode", db_path)
    if paths:
        return _ingest_dbs(conn, "opencode", paths)
    if db_path is None:
        msg_root = _resolve_storage_dir(storage_dir)
        if msg_root:
            return _ingest_json_storage(conn, msg_root)
    return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}


def ingest_kilo(conn, db_path=None):
    """Ingest Kilo CLI's database (the newer Kilo editor extension writes it too)."""
    return _ingest_dbs(conn, "kilo_cli", _databases("kilo_cli", db_path))


def ingest_micode(conn, db_path=None):
    """Ingest MiCode's database, without the sessions it imported from other tools."""
    return _ingest_dbs(conn, "micode", _databases("micode", db_path))
