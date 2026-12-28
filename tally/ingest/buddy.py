"""Tencent's CodeBuddy and WorkBuddy: <config>/projects/<folder>/<session>.jsonl. One program, two names.

Checked against the maker's package @tencent-ai/codebuddy-code 2.192.0, dist/codebuddy-headless.js:
line 5753 (UsageUtils.getCacheReadTokens and getCacheCreationTokens: the names the cache goes by, in that order),
line 1789 (getCurrentContextUsage: when the input holds the cache), line 1834 (WorkBuddy's config folder).
`message.usage` may name the counts with underscores (same line, resolveRawUsageSource); where its total_tokens is input
plus output, the input holds the cache.
A branch copies items with their times but may give them new ids (SessionUtils.cloneHistoryItemForFork, line 5753).
What the IDE extension logs is said nowhere by the maker and is not read.
"""

from ..config import HOME
from ..db import make_event
from .logs import first_time, given_title, keep_larger, number, scan_logs, table, text
from .utils import dedupe_paths, env_paths

CALLS = ("function_call", "reasoning", "model-usage")
# The tool's own lists, in its own order.
CACHE_READ = ("cache_read_input_tokens", "cacheReadInputTokens", "inputTokensDetails.cached_tokens",
              "prompt_tokens_details.cached_tokens", "input_tokens_details.cached_tokens", "prompt_cache_hit_tokens")
CACHE_WRITE = ("cache_creation_input_tokens", "cacheCreationInputTokens", "prompt_cache_write_tokens",
               "prompt_tokens_details.cache_creation_input_tokens", "prompt_tokens_details.cache_write_tokens",
               "input_tokens_details.cache_creation_input_tokens", "input_tokens_details.cache_write_tokens")
# With one of these the input holds the cache.
INCLUSIVE = ("prompt_tokens", "prompt_tokens_details", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
             "inputTokensDetails")

def _codebuddy_roots():
    return dedupe_paths(env_paths("TALLY_CODEBUDDY_DIR") + env_paths("CODEBUDDY_CONFIG_DIR") + [HOME / ".codebuddy"])


def _workbuddy_roots():
    return dedupe_paths(env_paths("TALLY_WORKBUDDY_DIR") + env_paths("WORKBUDDY_CONFIG_DIR") + [HOME / ".workbuddy"])


SOURCE_META = [
    {
        "id": "codebuddy",
        "label": "CodeBuddy",
        "paths_fn": _codebuddy_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "checked": "code",
    },
    {
        "id": "workbuddy",
        "label": "WorkBuddy",
        "paths_fn": _workbuddy_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "checked": "code",
    },
]


def _dig(value, path):
    for key in path.split("."):
        if isinstance(value, list):
            return sum(_dig(item, key) for item in value)
        value = table(value).get(key)
    return number(value)


def _first(data, paths):
    return next((n for n in (_dig(data, path) for path in paths) if n), 0)


def _tokens(data, message):
    """(input, cache_read, cache_write, output, input as written) of one item, or None."""
    raw = table(data.get("rawUsage"))
    usage = table(data.get("usage")) or table(table(message).get("usage"))
    read = _first(raw, CACHE_READ) or _first(usage, CACHE_READ)
    write = _first(raw, CACHE_WRITE) or _first(usage, CACHE_WRITE)
    total = whole = (number(usage.get("inputTokens")) or number(usage.get("input_tokens"))
                     or number(raw.get("prompt_tokens")) or number(raw.get("input_tokens")))
    out = (number(usage.get("outputTokens")) or number(usage.get("output_tokens"))
           or number(raw.get("completion_tokens")) or number(raw.get("output_tokens")))
    said = number(usage.get("total_tokens"))
    if (any(k in raw for k in INCLUSIVE) or _dig(usage, "inputTokensDetails.cached_tokens")
            or said and said == total + out and total >= read + write):
        total = max(0, total - read - write)
    return (total, read, write, out, whole) if total or read or write or out else None


def _reader(source, agent):
    def parse(obj, path, state, found, sessions):
        session = text(obj.get("sessionId")) or (
            path.parent.parent.name if path.parent.name == "subagents" else path.stem)
        kind = obj.get("type")
        if kind in ("custom-title", "ai-title"):
            title = given_title(obj.get("customTitle" if kind == "custom-title" else "aiTitle"))
            if kind == "custom-title":
                state["named"] = True
            if title and (kind == "custom-title" or not state.get("named")):
                sessions.setdefault(session, {})["title"] = title
            return
        if kind not in CALLS and not (kind == "message" and obj.get("role") == "assistant"):
            return
        data = table(obj.get("providerData"))
        tokens = _tokens(data, obj.get("message"))
        # Several items tell of one answer under one messageId. A traceId covers a whole turn and is no use.
        message_id = text(data.get("messageId"))
        ms = number(obj.get("timestamp"))
        if not (tokens and (message_id or text(obj.get("id"))) and ms):
            return
        if message_id:
            # Some servers count their messages from the start again: the size of the question tells two apart, and
            # where that is the same too, the time.
            name = "buddy:%s:%d" % (message_id, tokens[4])
            ms = first_time(state, name, ms)
            key = "%s:%d" % (name, ms)
        else:
            key = "buddy::%d:%d" % (tokens[4], ms)
        model = text(data.get("model")) or text(data.get("requestModelId")) or "unknown"
        purpose = text(data.get("agentPurpose")).lower()
        keep_larger(found, make_event(
            key, source, session, agent, "unknown", model,
            "compaction" if "compact" in purpose else "turn", ms, *tokens[:4],
            raw_model=text(data.get("requestModelId")) or model, fingerprint=model))
        cwd = text(obj.get("cwd"))
        if cwd:
            sessions.setdefault(session, {})["project"] = cwd

    return parse


def _session_logs(roots):
    return [p for root in roots for p in sorted((root / "projects").rglob("*.jsonl"))]


def ingest(conn, roots=None):
    return scan_logs(conn, "codebuddy", _session_logs(_codebuddy_roots() if roots is None else roots),
                     _reader("codebuddy", "CodeBuddy"), wanted=(b'sage"', b'-title"'))


def ingest_workbuddy(conn, roots=None):
    return scan_logs(conn, "workbuddy", _session_logs(_workbuddy_roots() if roots is None else roots),
                     _reader("workbuddy", "WorkBuddy"), wanted=(b'sage"', b'-title"'))
