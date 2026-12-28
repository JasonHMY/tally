"""Claude Code ingestor: ~/.claude/projects/**/*.jsonl (incl. subagents), reset-safe, 5m/1h cache."""

import json
import re
from pathlib import Path

from ..config import EFFORTS, HOME
from ..db import EVENT_COLUMNS, insert_events, make_event, meta_json, meta_set, meta_set_json, upsert_sessions
from .utils import LineScan, dedupe_paths, env_paths, is_dsbot_temp_dir, iso_ms, openbot_account_paths, xdg_config_home

CLAUDE_PROJECTS = HOME / ".claude/projects"
T3_COMPACTION = "T3 Code (background compaction)"  # what T3 Code calls the fork it compacts a session in, and goes on with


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
    message = obj.get("message") or {}
    usage = message.get("usage")
    model = message.get("model") or ""
    if not isinstance(usage, dict) or not model or model.startswith("<"):
        return None
    input_tokens = int(usage.get("input_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    output = int(usage.get("output_tokens") or 0)
    if not (input_tokens or cache_read or cache_write or output):
        return None
    cache_creation = usage.get("cache_creation")
    cache_write_1h = (
        int(cache_creation.get("ephemeral_1h_input_tokens") or 0)
        if isinstance(cache_creation, dict)
        else 0
    )
    # Claude Code writes one line per content block of the same API response; dedup by response id.
    call_id = message.get("id") or obj.get("requestId") or obj.get("uuid")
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
_TIME, _OUTPUT, _RAW, _ANSWERED = (EVENT_COLUMNS.split(", ").index(name) for name in ("time", "output", "raw_model", "fingerprint"))


def extra_runs(obj, event):
    """Events for the runs a response made besides its own, such as asking the advisor model."""
    message = obj.get("message") or {}
    parts = (message.get("usage") or {}).get("iterations")
    for index, part in enumerate(parts if isinstance(parts, list) else []):
        if not isinstance(part, dict) or part.get("type") not in _EXTRA_RUNS:
            continue
        inner = dict(message, model=part.get("model") or message.get("model"), id="%s:%d" % (event[0][7:], index), usage=part)
        # Another model was asked by the server itself, and nobody knows how hard it thought.
        own = {} if inner["model"] == message.get("model") else {"requestedModel": None, "effort": None}
        run = parse_claude_usage(dict(obj, message=inner, **own), event[2], event[_TIME])
        if run:
            yield run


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


def with_what_is_known(conn, event):
    """A resumed session copies earlier calls into its own file, but not when they were sent, and older versions not the
    model asked for. Keep what is known."""
    known = conn.execute("SELECT duration_ms, ttft_ms, raw_model FROM events WHERE id=? AND output=?", (event[0], event[_OUTPUT])).fetchone()
    if not known:
        return event
    if event[-2] is None:
        event = event[:-2] + tuple(known)[:2]
    return with_request(event, known[2])


def _discover_claude_files(projects_root):
    if not projects_root.exists():
        return [], 0
    excluded_dirs = 0
    try:
        for entry in projects_root.iterdir():
            if entry.is_dir() and is_dsbot_temp_dir(entry.name):
                excluded_dirs += 1
    except OSError:
        pass
    files = []
    for p in sorted(projects_root.rglob("*.jsonl")):
        try:
            rel = str(p.relative_to(projects_root))
        except ValueError:
            rel = str(p)
        if is_dsbot_temp_dir(rel):
            continue
        files.append(p)
    return files, excluded_dirs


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
        for p in root_files:
            try:
                key = str(p.resolve())
            except OSError:
                key = str(p)
            if key not in seen_real:
                seen_real.add(key)
                files.append(p)
    meta_set(conn, "claude_excluded_dsbot", excluded_dirs)

    total_events = 0
    seen_sessions = set()
    parents = {}
    done = 0
    for path in files:
        key = "claude_file_v3:" + str(path)
        state = meta_json(conn, key) or {"offset": 0}
        try:
            # A rewritten (shrunk) file is simply read again: call ids are stable, so nothing is counted twice.
            lines = LineScan(path, state)
            fallback_ms = int(path.stat().st_mtime * 1000)
        except OSError:
            continue
        if not lines.changed:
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
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            typ = obj.get("type")
            if typ == "api-request":
                rid = obj.get("id")
                start_ms = iso_ms(obj.get("timestamp"))
                if rid and start_ms:
                    req_starts[str(rid)] = start_ms
                continue
            session = obj.get("sessionId") or path.stem
            slot = info.setdefault(session, {"title": "", "cwd": "", "parent": ""})
            if typ in ("custom-title", "ai-title"):
                title = obj.get("customTitle") or obj.get("aiTitle") or obj.get("title")
                if title and title != T3_COMPACTION:
                    slot["title"] = title
                continue
            slot["cwd"] = obj.get("cwd") or slot["cwd"]
            if isinstance(obj.get("forkedFrom"), dict):
                slot["parent"] = obj["forkedFrom"].get("sessionId") or slot["parent"]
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
            event = parse_claude_usage(obj, session, fallback_ms, duration_ms=dur_ms, ttft_ms=wait_ms)
            if event:
                for one in (event, *extra_runs(obj, event)):
                    events[one[0]] = with_request(one, events[one[0]][_RAW] if one[0] in events else None)

        insert_events(conn, [with_what_is_known(conn, event) for event in events.values()])
        upsert_sessions(conn, [("claude", sid, v["title"], v["cwd"]) for sid, v in info.items()])
        tail_starts, tail_waits = (dict(list(d.items())[-64:]) for d in (req_starts, waits))
        meta_set_json(conn, key, dict(lines.mark, req_starts=tail_starts, waits=tail_waits))
        done += 1
        if done % 100 == 0:
            conn.commit()
        total_events += len(events)
        seen_sessions.update(info.keys())
        parents.update((sid, v["parent"]) for sid, v in info.items() if v["parent"])

    # A fork is called what the session it comes from is called. That one may be a fork itself, and read after it.
    while True:
        named = [("claude", sid, title_of(conn, parent), "") for sid, parent in parents.items() if not title_of(conn, sid)]
        named = [row for row in named if row[2]]
        if not named:
            break
        upsert_sessions(conn, named)

    return {
        "files": len(files),
        "events": total_events,
        "sessions": len(seen_sessions),
        "excluded": excluded_dirs,
    }
