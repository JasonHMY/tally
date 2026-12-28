"""DeepSeek Harness (`dsh`): <home>/sessions/<project>/<session>/session[.vN].jsonl[.zstd].

Checked against its source (deepseek-ai/dsh, a27af8b2): packages/llm/llm/src/types.ts:192 (TokenUsage: inputTokens is
uncached, reasoningTokens is part of outputTokens), packages/llm/token-meter/src/projection.ts (which of two
settlements of a step counts), and how it writes forks.
DS Bot is another tool with its own database (dsbot.py).
"""

import json
import re

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .codex import _read_zst_lines
from .logs import ODD, given_title, table, text
from .utils import dedupe_paths, env_paths, is_dsbot_temp_dir

try:
    from compression.zstd import ZstdError
except ImportError:
    ZstdError = EOFError

LOG_RE = re.compile(r"(.+?)(?:\.v(\d+))?\.jsonl(\.zstd)?")


def _roots():
    homes = env_paths("TALLY_DSH_DIR") + env_paths("DSH_HOME") + [HOME / ".dsh"]
    return dedupe_paths(home / "sessions" for home in homes)


SOURCE_META = [{
    "id": "dsh",
    "label": "DeepSeek Harness",
    "paths_fn": _roots,
    "missing": "无本地会话日志",
    "missing_en": "No local session logs found",
    "checked": "code",
    "partly": "The call that names a session leaves no usage and is not counted.",
}]


def _logs(roots):
    """One log per session. A migration leaves older generations behind, and a second home can hold a stale copy:
    the newest generation wins, then the file written last."""
    newest = {}
    for root in roots:
        for path in sorted(root.glob("*/*/session*.jsonl*")) + sorted(root.glob("*/*.jsonl*")):
            found = LOG_RE.fullmatch(path.name)
            if not found or not path.is_file():
                continue
            nested = path.parent.parent.parent == root
            if nested and found[1] != "session":
                continue
            name = path.parent.name if nested else found[1]
            try:
                rank = (int(found[2] or 0), path.stat().st_mtime_ns)
            except OSError:
                continue
            if name not in newest or rank > newest[name][0]:
                newest[name] = (rank, path)
    return [path for _, path in newest.values()]


def _lines(path):
    if path.name.endswith(".zstd"):
        yield from _read_zst_lines(path)
    else:
        with open(path, "rb") as handle:
            yield from handle


def _usage(value):
    """(input, cache_read, cache_write, output): input is uncached and output holds the reasoning."""
    value = table(value)
    keys = ("inputTokens", "cacheReadTokens", "cacheWriteTokens", "outputTokens")
    numbers = tuple(value.get(k, 0 if k.startswith("cache") else None) for k in keys)
    if all(type(n) is int and n >= 0 for n in numbers) and any(numbers):
        return numbers
    return None


def _read(path):
    """(header, {id: call}, title, whole) of one log."""
    header, title, calls, slots, starts, config = {}, "", {}, {}, {}, {}
    inherited = False
    whole = True

    def bill(data, time, usage, source, attempt):
        slot = (data.get("turn"), data.get("step"))
        state = slots.setdefault(slot, {"n": 0, "open": None})
        # The tool's meter: a later settlement of the same step replaces the earlier one, unless that one was final.
        key = state["open"]
        if key is None:
            key = "dsh:%s:%s:%s:%d" % (header["id"], slot[0], slot[1], state["n"])
            state["n"] += 1
        stream = data.get("stream") if isinstance(data.get("stream"), list) else []
        finished = any(table(r).get("type") == "chunk" and table(table(r).get("chunk")).get("type") == "finish"
                       for r in stream)
        state["open"] = None if attempt and finished else key
        duration = ttft = None
        start = starts.pop(slot, None)
        if start:
            duration = time - start
            first = [table(r).get("time0") for r in stream if str(table(r).get("type", "")).endswith("-chunks")]
            if first and type(first[0]) is int:
                ttft = first[0] - start
        calls[key] = ("turn", time, usage, source, duration, ttft)

    def take(event):
        nonlocal header, title, config, inherited
        kind, data = event.get("type"), table(event.get("data"))
        if kind == "session":
            header = event
            return
        seq, time = event.get("seq"), event.get("time")
        if not text(header.get("id")):
            return
        if type(header.get("seedLength")) is int and type(seq) is int and seq < header["seedLength"]:
            return
        if kind == "session/end-seed" and data.get("inherited") is True:
            # A fork: all before this is its parent's.
            calls.clear()
            slots.clear()
            starts.clear()
            inherited = True
        elif kind == "request/header":
            config = table(table(data.get("header")).get("config"))
        elif kind == "session/title" and table(data.get("source")).get("kind") in ("provider", "user"):
            title = given_title(data.get("title")) or title  # "fallback" is the first message
        elif kind == "llm/retry-started":
            slots.setdefault((data.get("turn"), data.get("step")), {"n": 0, "open": None})["open"] = None
        elif type(time) is not int:
            return
        elif kind == "step/start":
            starts[(data.get("turn"), data.get("step"))] = time
        elif kind == "assistant/message":
            source = table(table(data.get("message")).get("source"))
            usage = _usage(data.get("usage")) or _usage(_streamed(data))
            if usage:
                bill(data, time, usage, source, False)
        elif kind == "assistant/attempt":
            usage = _usage(_streamed(data))
            if usage:
                bill(data, time, usage, config, True)
        elif kind == "compaction/summary":
            usage = _usage(data.get("usage"))
            message = table(data.get("message"))
            ident = data.get("compactionId") or message.get("id")
            if usage and ident:
                source = data if data.get("model") else table(message.get("source"))
                calls["dsh:%s:c:%s" % (header["id"], ident)] = ("compaction", time, usage, source, None, None)

    try:
        for raw in _lines(path):
            if not raw.endswith(b"\n"):
                break  # still being written
            try:
                take(json.loads(raw))
            except ODD:
                continue
    except (EOFError, ZstdError):
        pass  # a half-written frame: the next append changes the file
    except OSError:
        whole = False
    if header.get("isSeeded") and not inherited:
        calls = {}  # the line that ends the copied part is not written yet
    return header, calls, title, whole


def _streamed(data):
    stream = data.get("stream")
    for record in reversed(stream if isinstance(stream, list) else []):
        chunk = table(table(record).get("chunk"))
        if chunk.get("type") == "usage":
            return chunk.get("usage")
    return None


def _event(key, session, call):
    kind, time, (inp, read, write, out), source, duration, ttft = call
    asked = text(source.get("model")) or "unknown"
    answered = text(table(table(source.get("replayState")).get("response")).get("responseModel")) or asked
    return make_event(key, "dsh", session, "DeepSeek Harness", text(source.get("provider"))[:40] or "unknown",
                      answered, kind, time, inp, read, write, out, raw_model=asked, fingerprint=answered,
                      duration_ms=duration, ttft_ms=ttft)


def ingest(conn, roots=None):
    files = events = excluded = 0
    sessions = []
    for path in _logs(_roots() if roots is None else roots):
        try:
            stat = path.stat()
        except OSError:
            continue
        files += 1
        key, mark = "dsh_file_v1:%s" % path, [stat.st_size, stat.st_mtime_ns]
        if meta_json(conn, key) == mark:
            continue
        header, calls, title, whole = _read(path)
        cwd = text(header.get("cwd"))
        if is_dsbot_temp_dir(cwd) or "/.dsbot/" in cwd.replace("\\", "/") + "/":
            excluded += 1
        elif text(header.get("id")):
            session = header["id"]
            insert_events(conn, [_event(k, session, call) for k, call in calls.items()])
            events += len(calls)
            sessions.append(("dsh", session, title, cwd))
        if whole:
            meta_set_json(conn, key, mark)
    upsert_sessions(conn, sessions)
    return {"files": files, "events": events, "sessions": len(sessions), "excluded": excluded}
