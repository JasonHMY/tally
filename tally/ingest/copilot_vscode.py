"""GitHub Copilot in VS Code: the chat sessions VS Code keeps, `chatSessions/<id>.jsonl` (a log of patches) or `.json`.

Format checked against VS Code's source (chatSessionOperationLog.ts, objectMutationLog.ts, chatModel.ts; commit
97b635a). Sessions of external agents (Copilot CLI and others) are only listed there, not stored, so they are not
counted twice. Of a turn VS Code keeps the output of all its model calls, but the input of the last one only; newer
versions also keep exact totals per model (`modelTotals`), which are then used. A `.json` session is read whole, so one
above 64 MB is left unread; what was counted of it stays.

`customTitle` is a given or generated name, except in chats saved by older versions, where it can be the first line of
the first message (chatModel.ts `normalizeSerializableChatData`, `getDefaultTitle`): a title that starts that line is
dropped. The message is looked at for that alone.
"""

import os
import sys
from pathlib import Path

from ..config import HOME
from ..db import insert_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import (count, dedupe_paths, env_paths, file_signature, garbled, is_dsbot_temp_dir, json_object,
                    parse_file_uri, xdg_config_home)

_APPS = ("Code", "Code - Insiders", "VSCodium")
MAX_BYTES = 64 << 20
_KEEP = ("requestId", "timestamp", "modelId", "promptTokens", "completionTokens", "lastCallCompletionTokens",
         "modelTotals", "result")


def discover_roots(custom_roots=None):
    """The `User` folders of VS Code and its builds."""
    if custom_roots is not None:
        return dedupe_paths(custom_roots)
    roots = env_paths("TALLY_COPILOT_VSCODE_DIRS")
    bases = [xdg_config_home(HOME)]
    if sys.platform == "darwin":
        bases.append(HOME / "Library/Application Support")
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        bases.append(Path(appdata))
    roots += [base / app / "User" for base in bases for app in _APPS]
    roots += [HOME / server / "data/User" for server in (".vscode-server", ".vscode-server-insiders")]
    return dedupe_paths(roots)


SOURCE_META = [{
    "id": "copilot_vscode", "label": "Copilot (VS Code)", "paths_fn": discover_roots, "checked": "code",
    "partly": "Of a turn with several model calls VS Code keeps the input of the last call only, and no cached share "
              "(newer versions keep exact totals for some agents).",
    "missing": "无本地聊天记录", "missing_en": "No local chat sessions found",
}]


def _slim(key, value):
    if key != "result":
        return value
    meta = value.get("metadata") if isinstance(value, dict) else None
    meta = meta if isinstance(meta, dict) else {}
    return {"metadata": {k: meta[k] for k in ("resolvedModel", "promptTokens", "outputTokens") if k in meta}}


def _request(obj):
    return {k: _slim(k, obj[k]) for k in _KEEP if k in obj} if isinstance(obj, dict) else {}


class _Session:
    """What of a chat session is needed, built up from its patch log. Requests that were taken back stay."""

    def __init__(self):
        self.title = ""
        self.first = ""  # the first line of the first message
        self.live = []  # as the file's paths index them
        self.all = []

    def add(self, requests, at=None):
        if not self.first and requests and isinstance(requests[0], dict):
            message = requests[0].get("message")
            text = message.get("text") if isinstance(message, dict) else message
            self.first = str(text or "").split("\n")[0].strip()
        new = [_request(r) for r in requests if isinstance(r, dict)]
        if at is not None:
            del self.live[at:]
        self.live += new
        self.all += new

    def apply(self, entry):
        kind, path, value = entry.get("kind"), entry.get("k"), entry.get("v")
        if kind == 0 and isinstance(value, dict):
            self.title = value.get("customTitle") or ""
            self.live = []
            self.add(value.get("requests") or [])
        elif not isinstance(path, list) or not path:
            return
        elif path == ["customTitle"] and kind == 1:
            self.title = value
        elif path == ["requests"] and kind == 2:
            self.add(value or [], entry.get("i"))
        elif path == ["requests"] and kind == 1:
            self.live = []
            self.add(value or [])
        elif len(path) >= 3 and path[0] == "requests" and path[2] in _KEEP and kind == 1:
            if type(path[1]) is int and 0 <= path[1] < len(self.live):
                target = self.live[path[1]]
                for step in path[2:-1]:
                    target = target.setdefault(step, {}) if isinstance(target, dict) else {}
                if isinstance(target, dict):
                    target[path[-1]] = _slim(path[-1], value) if len(path) == 3 else value

    @property
    def name(self):
        title = self.title.strip() if isinstance(self.title, str) else ""
        return "" if self.first.startswith(title) else title

    def requests(self, sid):
        latest = {}
        for request in self.all:
            # one without an id is known by the moment it was asked: its place moves when another is taken out
            key = request.get("requestId") or "%s:%s" % (sid, count(request.get("timestamp")))
            latest[key] = request
        return latest.items()


def _read(path):
    session = _Session()
    if path.suffix == ".json":
        whole = json_object(path.read_bytes())
        session.apply({"kind": 0, "v": whole})
        return session
    with open(path, "rb") as handle:
        for raw in handle:
            if raw.endswith(b"\n"):
                entry = json_object(raw)
                if entry is not None:
                    session.apply(entry)
    return session


def _several_calls(request, totals):
    """Whether the totals of a turn are known to hold more than one call of their one model: input and output are both
    larger than the last call's, which `promptTokens` and `lastCallCompletionTokens` say. Some hosts give the whole turn
    as the last call, and after a compaction by hand it has no output and `promptTokens` is how small the chat became:
    neither tells. With several models, nothing says which of them the last call was. (The agent hosts of commit ad79150:
    Copilot's and Codex's give the last call, Claude's the turn.)
    """
    if len({str(total["model"]) for total in totals}) != 1:
        return False
    return all(0 < count(request.get(last)) < sum(count(total.get(key)) for total in totals)
               for last, key in (("promptTokens", "inputTokens"), ("lastCallCompletionTokens", "outputTokens")))


def _events(request_id, request, sid):
    meta = (request.get("result") or {}).get("metadata") or {}
    vendor, _, asked = str(request.get("modelId") or "").partition("/")
    if not asked:
        vendor, asked = "", vendor
    provider = vendor if vendor not in ("", "copilot") else "github"
    ms = count(request.get("timestamp"))
    totals = request.get("modelTotals")
    totals = [t for t in totals if isinstance(t, dict) and t.get("model")] if isinstance(totals, list) else []
    if totals:
        by_model = {}
        for total in totals:
            if garbled(total, ("inputTokens", "cachedTokens", "outputTokens")):
                continue
            cached = count(total.get("cachedTokens"))
            known = by_model.setdefault(str(total["model"]), [0, 0, 0])
            for i, n in enumerate((max(0, count(total.get("inputTokens")) - cached), cached,
                                   count(total.get("outputTokens")))):
                known[i] += n
        found = [(":" + model, model, *tokens) for model, tokens in by_model.items()]
    elif garbled(request, ("promptTokens", "completionTokens")) or garbled(meta, ("promptTokens", "outputTokens")):
        return []
    else:
        model = str(meta.get("resolvedModel") or asked)
        found = [("", model,
                  count(request.get("promptTokens")) or count(meta.get("promptTokens")), 0,
                  count(request.get("completionTokens")) or count(meta.get("outputTokens")))]
    kind = "session" if _several_calls(request, totals) else "turn"
    return [make_event("copilot_vscode:%s%s" % (request_id, suffix), "copilot_vscode", sid, "Copilot", provider,
                       model, kind, ms, fresh, cached, 0, output)
            for suffix, model, fresh, cached, output in found if model and ms and (fresh or cached or output)]


def _settle(conn, request_id, rows):
    """The rows of a request that stand beside what is already counted of it, maybe from another copy of its chat."""
    plain = "copilot_vscode:%s" % request_id
    kept = []
    for row in rows:
        if not row[9]:  # no row (db.make_event): it replaces nothing
            continue
        if conn.execute("SELECT 1 FROM events WHERE id=? AND output>?", (row[0], row[14])).fetchone():
            continue  # an older copy
        if row[0] != plain:  # totals per model replace the one row from before them
            conn.execute("DELETE FROM events WHERE id=?", (plain,))
        elif conn.execute("SELECT 1 FROM events WHERE id>? AND id<? AND calls>0",
                          (plain + ":", plain + ";")).fetchone():
            continue
        kept.append(row)
    return kept


def _project(chats):
    """The folder of a `workspaceStorage/<hash>/chatSessions` directory."""
    try:
        info = json_object((chats.parent / "workspace.json").read_bytes()) or {}
    except OSError:
        return ""
    uri = str(info.get("folder") or info.get("workspace") or "")
    return parse_file_uri(uri) if uri.startswith("file://") else ""


def ingest(conn, roots=None):
    files, events, sessions = 0, 0, set()
    for root in discover_roots(roots):
        # a chat that moved into a folder leaves its older copy behind: read that one first, the newer one wins
        for pattern in ("globalStorage/emptyWindowChatSessions", "profiles/*/globalStorage/emptyWindowChatSessions",
                        "workspaceStorage/*/chatSessions"):
            for chats in sorted(root.glob(pattern)):
                for path in sorted(chats.glob("*.json*")):
                    if path.suffix not in (".json", ".jsonl"):
                        continue
                    files += 1
                    key = "copilot_vscode_v2:" + str(path)  # v2: every chat is read once more, for the kind
                    try:
                        signature = file_signature(path)
                        if meta_json(conn, key) == signature:
                            continue
                        if path.suffix == ".json" and path.stat().st_size > MAX_BYTES:
                            continue
                        session = _read(path)
                    except OSError:
                        continue
                    project = _project(chats)
                    if not is_dsbot_temp_dir(project):
                        rows = [row for rid, request in session.requests(path.stem)
                                for row in _settle(conn, rid, _events(rid, request, path.stem))]
                        if rows:
                            insert_events(conn, rows)
                            upsert_sessions(conn, [("copilot_vscode", path.stem, session.name, project)])
                            events += len(rows)
                            sessions.add(path.stem)
                    meta_set_json(conn, key, signature)
    return {"files": files, "events": events, "sessions": len(sessions), "excluded": 0}
