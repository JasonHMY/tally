"""Claude Code ingestor: ~/.claude/projects/**/*.jsonl (incl. subagents), reset-safe, 5m/1h cache."""

import itertools
import json
import os
import re
from pathlib import Path

from ..config import EFFORTS, HOME
from ..db import EVENT_COLUMNS, insert_events, make_event, meta_get, meta_json, meta_set, meta_set_json, upsert_sessions
from .utils import (
    LineScan, Pace, dedupe_paths, env_paths, is_dsbot_temp_dir, iso_ms, json_object, name_of, nested, one_record,
    openbot_account_paths, text_of, timed, token_count, xdg_config_home,
)

CLAUDE_PROJECTS = HOME / ".claude/projects"
T3_COMPACTION = "T3 Code (background compaction)"  # what T3 Code calls the fork it compacts a session in, and goes on with


def _desktop_app_projects():
    """The `.claude` that each agent session of Claude's desktop app has to itself, at one of two depths. The
    `audit.jsonl` beside it repeats the same calls and is not read."""
    sessions = HOME / "Library/Application Support/Claude/local-agent-mode-sessions"
    return [path for pattern in ("*/*/local_*", "*/*/agent/local_*") for path in sorted(sessions.glob(pattern + "/.claude/projects"))]


def discover_roots(projects_root=None):
    """Discover Claude Code `projects/` directories (CLAUDE_CONFIG_DIR, XDG, default ~/.claude)."""
    if projects_root is not None:
        return [Path(projects_root).expanduser()]
    raw = []
    for var in ("TALLY_CLAUDE_DIR", "CLAUDE_CONFIG_DIR"):
        for p in env_paths(var, split_comma=True):
            raw.append(p if p.name == "projects" else (p / "projects"))
    raw.extend([
        CLAUDE_PROJECTS,
        xdg_config_home(HOME) / "claude/projects",
        HOME / ".config/claude/projects",
        *openbot_account_paths(HOME, "projects"),
        *_desktop_app_projects(),
    ])
    return dedupe_paths(raw)


SOURCE_META = [
    {
        "id": "claude",
        "label": "Claude Code",
        "paths_fn": discover_roots,
        "missing": "无本地日志",
        "missing_en": "No local logs found",
        "meta_excluded_key": "claude_excluded_dsbot",
    }
]


_MODEL_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}", re.I)  # no address, path or sentence
_REQUEST = re.compile(r"(.*?)(?: \((\w+)\))?(?: \[(\w+)\])?", re.S)


def request_text(name, effort, speed):
    text = name + (" (%s)" % effort if effort else "") + (" [%s]" % speed if speed else "")
    return text if len(text) <= 200 else name  # what the hub takes


def asked_for(obj, model, speed):
    """The model asked for, how hard it was to think and how fast. These leave the machine, so nothing but a name and
    known words is taken from the log."""
    asked, effort = obj.get("requestedModel"), obj.get("effort")
    asked = asked.split("[")[0].strip() if isinstance(asked, str) else ""
    return request_text(asked if _MODEL_NAME.fullmatch(asked) else model,
                        effort if isinstance(effort, str) and effort in EFFORTS else "", "fast" if speed == "fast" else "")


def parse_claude_usage(obj, session, fallback_ms, duration_ms=None, ttft_ms=None):
    if obj.get("type") != "assistant" or obj.get("isApiErrorMessage"):
        return None
    message = nested(obj.get("message"))
    usage = message.get("usage")
    model = name_of(message.get("model"))
    if not isinstance(usage, dict) or not model or model.startswith("<"):
        return None
    input_tokens = token_count(usage.get("input_tokens"))
    cache_read = token_count(usage.get("cache_read_input_tokens"))
    cache_write = token_count(usage.get("cache_creation_input_tokens"))
    output = token_count(usage.get("output_tokens"))
    if not (input_tokens or cache_read or cache_write or output):
        return None
    cache_creation = usage.get("cache_creation")
    cache_write_1h = (
        token_count(cache_creation.get("ephemeral_1h_input_tokens"))
        if isinstance(cache_creation, dict)
        else 0
    )
    # Claude Code writes one line per content block of the same API response; dedup by response id. In the
    # logs this was checked with no id stood for two requests, so a second request under one id is not told apart.
    call_id = name_of(message.get("id") or obj.get("requestId") or obj.get("uuid"))
    if not call_id:
        return None
    return make_event(
        "claude:%s" % call_id,
        "claude",
        session,
        "Claude Code",
        "anthropic",
        model,
        "turn",
        iso_ms(obj.get("timestamp")) or fallback_ms,
        input_tokens,
        cache_read,
        cache_write,
        output,
        cache_write_1h,
        raw_model=asked_for(obj, model, usage.get("speed")),  # `model` is what answered
        fingerprint=model,
        duration_ms=duration_ms,
        ttft_ms=ttft_ms,
    )


def first_output_ms(obj):
    """When this line's block began, if it is the response's first one. Text blocks do not say how long they took."""
    took = obj.get("thinkingDurationMs") or obj.get("toolInputStreamMs")
    if obj.get("apiBlockIndex") != 0 or not isinstance(took, (int, float)):
        return None
    return iso_ms(obj.get("timestamp")) - took


# Extra model runs inside one response. `usage` leaves them out of its totals; the "message" parts are in.
_EXTRA_RUNS = ("advisor_message", "compaction")
_SESSION, _RAW, _ANSWERED, _TIME, _INPUT, _OUTPUT, _DURATION = (EVENT_COLUMNS.split(", ").index(name) for name in (
    "session", "raw_model", "fingerprint", "time", "input", "output", "duration_ms"))


def extra_runs(conn, obj, event):
    """Events for the runs a response made besides its own, such as asking the advisor model. Each stands alone: a bad
    one leaves out itself."""
    message = obj.get("message") or {}
    parts = (message.get("usage") or {}).get("iterations")
    for index, part in enumerate(parts if isinstance(parts, list) else []):
        if not isinstance(part, dict) or part.get("type") not in _EXTRA_RUNS:
            continue
        inner = dict(message, model=part.get("model") or message.get("model"), id="%s:%d" % (event[0][7:], index), usage=part)
        # Another model was asked by the server itself, and nobody knows how hard it thought.
        own = {} if inner["model"] == message.get("model") else {"requestedModel": None, "effort": None}
        with one_record(conn, "claude"):
            run = parse_claude_usage(dict(obj, message=inner, **own), event[2], event[_TIME])
            if run:
                yield timed(run)


def title_of(conn, session):
    row = conn.execute("SELECT title FROM sessions WHERE source = 'claude' AND id = ?", (session,)).fetchone()
    return row[0] if row and row[0] != T3_COMPACTION else ""


def with_request(event, known):
    """The event with what only another copy of the call says of the request. A copy that does not say which model was
    asked for has the one that answered there."""
    if not known or known == event[_RAW]:
        return event
    (name, effort, speed), old = (_REQUEST.fullmatch(text).groups() for text in (event[_RAW], known))
    asked = old[0] if name == event[_ANSWERED] and _MODEL_NAME.fullmatch(old[0]) else name
    text = request_text(asked, effort or old[1], speed or old[2])
    return event[:_RAW] + (text,) + event[_RAW + 1:]


# A session that goes on from another one begins with a copy of it: the same ids, times and `requestRef`, but marked with
# `forkedFrom` and without the "api-request" line. How well a line shows whose call it is; 0 is a row from before this.
COPY, UNMARKED, ASKED = 1, 2, 3
FORK = "claude_fork:"  # and the session: which one it goes on from
UNNAMED = "claude_unnamed"  # the forks among what a run has read, until it comes to their names at its end


def claim(event, proof):
    """Whose call it is and when it was: of two lines the greater one says so. First the better proof, then the earlier
    line, which is the answer's first block, however many are still to come."""
    return proof, -event[_TIME], event[_SESSION]


def went_on_from(session, older, forks):
    """Whether the session is a fork of the older one, or a fork of a fork. forks: {session: the one it says it is from}"""
    seen = set()
    while session in forks and session not in seen:
        seen.add(session)
        session = forks[session]
        if session == older:
            return True
    return False


def merged(one, other, forks):
    """What two lines say of the same call, in whichever order they were read: (event, proof). The usage is the fullest
    one, as an answer that is still coming writes down less."""
    later = claim(*other) > claim(*one)
    if one[1] == other[1] == COPY:  # two copies name different sessions, and one of these had the call from the other
        later = (later or went_on_from(one[0][_SESSION], other[0][_SESSION], forks)) and not went_on_from(other[0][_SESSION], one[0][_SESSION], forks)
    if later:
        one, other = other, one
    size = lambda event: (event[_OUTPUT], sum(event[_INPUT:_OUTPUT]), event[_INPUT:_OUTPUT])
    fuller = one[0] if size(one[0]) >= size(other[0]) else other[0]
    event = list(fuller)
    event[_SESSION], event[_TIME], event[_RAW] = one[0][_SESSION], one[0][_TIME], one[0][_RAW]
    if size(one[0]) == size(other[0]):  # a copy does not say when the call was sent
        event[_DURATION:] = [max(filter(None, times), default=None) for times in zip(one[0][_DURATION:], other[0][_DURATION:])]
    return with_request(tuple(event), other[0][_RAW]), one[1]


def store(conn, found, forks):
    """found: {id: (event, proof)}, each extra run after the response it belongs to."""
    changed = []
    for key, new in found.items():
        row = conn.execute("SELECT %s, proof FROM events WHERE id=?" % EVENT_COLUMNS, (key,)).fetchone()
        old = (tuple(row)[:-1], row["proof"]) if row else None
        if old:
            new = merged(new, old, forks)
        owner = found.get(key.rpartition(":")[0])
        if owner:
            new = (new[0][:_SESSION] + (owner[0][_SESSION],) + new[0][_SESSION + 1:_TIME] + (owner[0][_TIME],) + new[0][_TIME + 1:], owner[1])
        found[key] = new
        if new != old:
            changed.append(new)
    insert_events(conn, [event for event, _ in changed])
    conn.executemany("UPDATE events SET proof=? WHERE id=?", [(proof, event[0]) for event, proof in changed])
    # Its extra runs may have been read before, from a copy.
    conn.executemany("UPDATE events SET session=?1, time=?2, dirty=1 WHERE id>?3||':' AND id<?3||';' AND (session, time) IS NOT (?1, ?2)",
                     [(event[_SESSION], event[_TIME], event[0]) for event, _ in changed])


def _discover_claude_files(projects_root):
    """[(path, its real path)] of every *.jsonl, in the order and with the names of `sorted(root.rglob("*.jsonl"))`: a
    link to a file is one, a link to a folder is not looked into. A folder is listed once and only a link is resolved,
    as there may be thousands of files and this runs often."""
    if not projects_root.exists():
        return [], 0
    excluded_dirs = 0
    found = []
    top = str(projects_root)
    stack = [("" if top == "." else top, os.path.realpath(top), "")]
    while stack:
        folder, real, below = stack.pop()
        try:
            with os.scandir(folder or ".") as entries:
                entries = list(entries)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            try:
                link = entry.is_symlink()
                if not below and is_dsbot_temp_dir(name) and entry.is_dir():
                    excluded_dirs += 1
                inside = not link and entry.is_dir(follow_symlinks=False)
            except OSError:
                link = inside = False
            path, rel = os.path.join(folder, name), os.path.join(below, name)
            if os.path.normcase(name).endswith(".jsonl") and not is_dsbot_temp_dir(rel):
                found.append((path, os.path.realpath(path) if link else os.path.join(real, name)))
            if inside:
                stack.append((path, os.path.join(real, name), rel))
    found.sort(key=lambda one: os.path.normcase(one[0]).split(os.sep))
    return found, excluded_dirs


def ingest(conn, projects_root=None):
    """Ingest Claude Code JSONL logs incrementally, one file at a time."""
    roots = [r for r in discover_roots(projects_root) if r.exists()]
    if not roots:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    files = []
    excluded_dirs = 0
    seen_real = set()
    for root in roots:
        root_files, root_excl = _discover_claude_files(root)
        excluded_dirs += root_excl
        for name, real in root_files:
            if real not in seen_real:
                seen_real.add(real)
                files.append(name)
    meta_set(conn, "claude_excluded_dsbot", excluded_dirs)

    # A version from before `proof` keeps its place under v3 and lets the copy it reads last win. If it ran since, all is
    # read again. A row that is replaced gets a new rowid.
    older = str(conn.execute("SELECT MAX(rowid) FROM meta WHERE k GLOB 'claude_file_v3:*'").fetchone()[0])
    if older != meta_get(conn, "claude_v3_seen"):
        conn.execute("DELETE FROM meta WHERE k GLOB 'claude_file_v4:*'")
        conn.execute("UPDATE events SET proof=0 WHERE source='claude' AND proof<>0")
        meta_set(conn, "claude_v3_seen", older)
    forks = {row[0][len(FORK):]: row[1] for row in conn.execute("SELECT k, v FROM meta WHERE k GLOB ?", (FORK + "*",))}

    states = dict(conn.execute("SELECT k, v FROM meta WHERE k GLOB 'claude_file_v4:*'"))  # all at once
    total_events = 0
    seen_sessions = set()
    kept = meta_json(conn, UNNAMED)  # of a run that was ended on the way
    parents = dict(kept or {})
    pace = Pace()
    for name in files:
        key = "claude_file_v4:" + name  # the marks of v3 stay, for a version that is taken back
        try:
            state = json.loads(states[key]) or {"offset": 0}
        except (KeyError, TypeError, ValueError):
            state = {"offset": 0}
        path = Path(name)
        try:
            # A rewritten (shrunk) file is simply read again: call ids are stable, so nothing is counted twice.
            lines = LineScan(path, state)
            if not lines.changed:
                continue
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            continue
        if lines.reset:
            state = {"offset": 0}
        events = {}
        info = {}
        raw_starts = state.get("req_starts") if isinstance(state, dict) else None
        req_starts = dict(raw_starts) if isinstance(raw_starts, dict) else {}
        waits = dict(state.get("waits") or {})  # request -> time to its first output, for the lines of its other blocks
        for raw in lines:
            has_title_hint = b'"custom-title"' in raw or b'"ai-title"' in raw
            has_req_hint = b'"api-request"' in raw
            if not has_title_hint and not has_req_hint and b'"usage"' not in raw:
                continue
            obj = json_object(raw)
            if obj is None:
                continue
            typ = obj.get("type")
            if typ == "api-request":
                rid = obj.get("id")
                start_ms = iso_ms(obj.get("timestamp"))
                if rid and start_ms:
                    req_starts[str(rid)] = start_ms
                continue
            session = origin = None
            with one_record(conn, "claude"):
                fork = obj.get("forkedFrom")
                origin = name_of(fork.get("sessionId")) if isinstance(fork, dict) else ""
                session = name_of(obj.get("sessionId")) or path.stem
            if session is None:
                continue
            slot = info.setdefault(session, {"title": "", "cwd": "", "parent": ""})
            if typ in ("custom-title", "ai-title"):
                title = text_of(obj.get("customTitle") or obj.get("aiTitle") or obj.get("title"))
                if title and title != T3_COMPACTION:
                    slot["title"] = title
                continue
            slot["cwd"] = text_of(obj.get("cwd")) or slot["cwd"]
            slot["parent"] = origin or slot["parent"]
            if origin and forks.get(session) != origin:
                forks[session] = origin
                meta_set(conn, FORK + session, origin)
            dur_ms = wait_ms = None
            req_ref = obj.get("requestRef")
            if req_ref:
                start_ms = req_starts.get(str(req_ref))
                end_ms = iso_ms(obj.get("timestamp"))
                if start_ms and end_ms and end_ms > start_ms:
                    dur_ms = end_ms - start_ms
                    first_ms = first_output_ms(obj)
                    if first_ms and first_ms > start_ms:
                        waits[str(req_ref)] = first_ms - start_ms
                wait_ms = waits.get(str(req_ref))
            with one_record(conn, "claude"):
                event = parse_claude_usage(obj, origin or session, fallback_ms, duration_ms=dur_ms, ttft_ms=wait_ms)
                if event:
                    proof = COPY if origin else ASKED if req_ref and str(req_ref) in req_starts else UNMARKED
                    for one in itertools.chain((timed(event),), extra_runs(conn, obj, event)):
                        events[one[0]] = merged((one, proof), events[one[0]], forks) if one[0] in events else (one, proof)

        store(conn, events, forks)
        upsert_sessions(conn, [("claude", sid, v["title"], v["cwd"]) for sid, v in info.items()])
        tail_starts, tail_waits = (dict(list(d.items())[-64:]) for d in (req_starts, waits))
        meta_set_json(conn, key, dict(lines.mark, req_starts=tail_starts, waits=tail_waits))
        total_events += len(events)
        seen_sessions.update(info.keys())
        parents.update((sid, v["parent"]) for sid, v in info.items() if v["parent"])
        if pace.due(events):
            if parents != (kept or {}):
                kept = dict(parents)
                meta_set_json(conn, UNNAMED, kept)
            conn.commit()

    # A fork is called what the session it comes from is called. That one may be a fork itself, and read after it.
    while True:
        named = [("claude", sid, title_of(conn, parent), "") for sid, parent in parents.items() if not title_of(conn, sid)]
        named = [row for row in named if row[2]]
        if not named:
            break
        upsert_sessions(conn, named)
    if kept is not None:
        conn.execute("DELETE FROM meta WHERE k=?", (UNNAMED,))

    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": excluded_dirs,
    }
