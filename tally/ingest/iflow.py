"""iFlow CLI ingestor: ~/.iflow/projects/<project>/<session>.jsonl.

Checked against the npm package @iflow-ai/iflow-cli 0.5.19: every reply is logged in a Claude-like form, but only
headless (-p) runs fill in the token numbers; interactive sessions write zeros, which are left out.
"""

import json
from pathlib import Path

from ..config import HOME
from ..db import insert_events, insert_new_events, make_event, meta_json, meta_set_json, upsert_sessions
from .utils import LineScan, dedupe_paths, env_paths, is_dsbot_temp_dir, iso_ms


def discover_roots(custom_roots=None):
    """iFlow's own folder: IFLOW_HOME names it, else ~/.iflow."""
    if custom_roots is not None:
        return dedupe_paths([custom_roots] if isinstance(custom_roots, (str, Path)) else custom_roots)
    return dedupe_paths(env_paths("TALLY_IFLOW_DIR") + env_paths("IFLOW_HOME") + [HOME / ".iflow"])


SOURCE_META = [
    {
        "id": "iflow",
        "label": "iFlow CLI",
        "paths_fn": discover_roots,
        "missing": "无本地会话日志",
        "missing_en": "No local session logs found",
        "checked": "code",
        "partly": "Only headless (-p) runs record token counts; interactive sessions write zeros. "
        "Cache reads are not separated from input.",
    }
]


def ingest(conn, roots=None):
    """Ingest the replies with recorded numbers, incrementally."""
    totals = {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    seen_sessions = set()
    for root in discover_roots(roots):
        for path in sorted(root.glob("projects/*/*.jsonl")):
            totals["files"] += 1
            key = "iflow_file_v1:" + str(path)
            try:
                lines = LineScan(path, meta_json(conn, key) or {"offset": 0})
                if not lines.changed:
                    continue
                events, projects = {}, {}
                for raw in lines:
                    if b'"usage"' not in raw:
                        continue
                    try:
                        row = json.loads(raw)
                        msg = row["message"]
                        usage = msg["usage"]
                        inp = usage.get("input_tokens") or 0  # make_event says whether it is a count
                        out = usage.get("output_tokens") or 0
                        ms = iso_ms(row.get("timestamp"))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
                    cwd = str(row.get("cwd") or "")
                    if row.get("type") != "assistant" or not (inp or out) or not ms or is_dsbot_temp_dir(cwd):
                        continue
                    session = str(row.get("sessionId") or path.stem)
                    event_id = "iflow:%s" % (row.get("uuid") or "%s:%s" % (session, msg.get("id") or ms))
                    events[event_id] = make_event(
                        event_id, "iflow", session, "iFlow CLI", "unknown", msg.get("model") or "unknown", "turn",
                        ms, inp, 0, 0, out,
                    )
                    projects[session] = cwd
            except OSError:
                continue
            # A session carried into another file repeats the uuid: whoever had it first keeps it.
            own = [e for e in events.values() if e[2] == path.stem]
            insert_events(conn, own)
            insert_new_events(conn, [e for e in events.values() if e[2] != path.stem])
            upsert_sessions(conn, [("iflow", s, "", cwd) for s, cwd in projects.items()])
            totals["events"] += len(events)
            seen_sessions.update(projects)
            meta_set_json(conn, key, lines.mark)
    totals["sessions"] = len(seen_sessions)
    return totals
