"""Ingestor registry, incremental refresh and orchestrator."""

import threading
import time
import traceback
from pathlib import Path

from ..config import HUB
from ..db import keep_rows, open_db, sweep_copies
from . import (
    amp,
    antigravity,
    auggie,
    buddy,
    cherrystudio,
    claude,
    cline_family,
    codex,
    commandcode,
    copilot,
    copilot_vscode,
    cursor_cache,
    devin,
    droid,
    dsbot,
    dsh,
    gemini_cli,
    grok,
    iflow,
    junie,
    kimi,
    ledger,
    mcode,
    mux,
    openclaw,
    opencode,
    openwebui,
    pi,
    qoder,
    qwen_code,
    sqlite_agents,
    vibe,
    zcode,
    zed,
)

REFRESH_SECONDS = 20
INGEST_LOCK = threading.Lock()
clock = time.monotonic
_NOW = ("", 0.0)  # whose logs are being read, and since when
_LAST_INGEST = {}
ALLOW_INGEST = True

INGESTORS = (
    ("dsbot", dsbot.ingest),
    ("codex", codex.ingest),
    ("antigravity", antigravity.ingest),
    ("claude", claude.ingest),
    ("ledger", ledger.ingest),  # runs of Codex and Claude Code that have no log
    ("grok", grok.ingest),
    ("devin", devin.ingest),
    ("pi", pi.ingest),
    ("omp", pi.ingest_omp),
    ("step_code", pi.ingest_step),
    ("opencode", opencode.ingest),
    ("kilo_cli", opencode.ingest_kilo),
    ("micode", opencode.ingest_micode),
    ("kimi", kimi.ingest),
    ("amp", amp.ingest),
    ("droid", droid.ingest),
    ("openclaw", openclaw.ingest),
    ("copilot", copilot.ingest),
    ("gemini_cli", gemini_cli.ingest),
    ("qwen_code", qwen_code.ingest),
    ("iflow", iflow.ingest),
    ("cline_family", cline_family.ingest),
    ("vibe", vibe.ingest),
    ("goose", sqlite_agents.ingest_goose),
    ("hermes", sqlite_agents.ingest_hermes),
    ("zed", zed.ingest),
    ("copilot_vscode", copilot_vscode.ingest),
    ("junie", junie.ingest),
    ("auggie", auggie.ingest),
    ("commandcode", commandcode.ingest),
    ("mux", mux.ingest),
    ("openwebui", openwebui.ingest),
    ("cursor_cache", cursor_cache.ingest),
    ("dsh", dsh.ingest),
    ("codebuddy", buddy.ingest),
    ("workbuddy", buddy.ingest_workbuddy),
    ("qoder", qoder.ingest),
    ("qodercn", qoder.ingest_cn),
    ("zcode", zcode.ingest),
    ("mcode", mcode.ingest),
    ("cherrystudio", cherrystudio.ingest),  # after claude: it shares that reader's ids
)

DAILY_SOURCES = HUB["daily"]

SOURCE_INFO = (
    dsbot.SOURCE_META
    + devin.SOURCE_META
    + antigravity.SOURCE_META
    + claude.SOURCE_META
    + codex.SOURCE_META
    + grok.SOURCE_META
    + pi.SOURCE_META
    + opencode.SOURCE_META
    + kimi.SOURCE_META
    + amp.SOURCE_META
    + droid.SOURCE_META
    + openclaw.SOURCE_META
    + copilot.SOURCE_META
    + gemini_cli.SOURCE_META
    + qwen_code.SOURCE_META
    + iflow.SOURCE_META
    + cline_family.SOURCE_META
    + vibe.SOURCE_META
    + sqlite_agents.SOURCE_META
    + zed.SOURCE_META
    + copilot_vscode.SOURCE_META
    + junie.SOURCE_META
    + auggie.SOURCE_META
    + commandcode.SOURCE_META
    + mux.SOURCE_META
    + openwebui.SOURCE_META
    + cursor_cache.SOURCE_META
    + dsh.SOURCE_META
    + buddy.SOURCE_META
    + qoder.SOURCE_META
    + zcode.SOURCE_META
    + mcode.SOURCE_META
    + cherrystudio.SOURCE_META
    + [{"id": key, "label": label} for key, label in DAILY_SOURCES.items()]
)

LABELS = {"cline_family": "Cline", "cursor_cache": "Cursor", **{s["id"]: s["label"] for s in SOURCE_INFO}}

# Readers whose numbers were compared with what the tool itself says; a newer reader has "checked": "real" of its own.
CHECKED = {"antigravity", "claude", "codex", "cursor", "grok"}

# What `partly` of a reader comes down to. The page has a word for each of these; without one it shows the sentence in English only.
PARTLY = {
    "cherrystudio": "old",
    "cline": "deleted",
    "commandcode": "side",
    "copilot": "old",
    "copilot_vscode": "last",
    "dsh": "side",
    "gemini_cli": "side",
    "iflow": "headless",
    "kimi": "reported",
    "openwebui": "reported",
    "qoder": "own",
    "qodercn": "own",
    "qwen_code": "cache",
    "roo_code": "side",
    "zcode": "old",
    "zed": "session",
    "zoo_code": "side",
}

# Tools whose use cannot be read, and why. The words are in web/js/lang ("unread.<reason>").
UNREADABLE = {
    "server": (
        "Amazon Q Developer CLI", "Baidu Comate", "Doubao / MarsCode", "Raycast AI",
        "Tongyi Lingma", "Trae", "Trae CN", "Warp", "Windsurf",
    ),
    "estimate": ("Aider", "Continue"),
    "money": ("Codebuff", "Crush"),
    "bare": ("Chatbox", "LM Studio", "Ollama"),
    "place": ("trae-agent",),
    "sample": ("CodeBuddy IDE extension", "Kiro", "Muse Code"),
}


def known_tools(conn):
    """Every tool Tally reads, those with something in the database first, and those it cannot read."""
    # From one source to the next along the index: the calls themselves are not gone through.
    used = {row[0] for row in conn.execute(
        "WITH RECURSIVE own(source) AS (SELECT min(source) FROM events UNION ALL "
        "SELECT (SELECT min(source) FROM events WHERE source > own.source) FROM own WHERE own.source IS NOT NULL) "
        "SELECT source FROM own WHERE source IS NOT NULL")}
    read = [{
        "id": s["id"],
        "name": s["label"],
        "used": s["id"] in used,
        "checked": s["id"] in CHECKED or s.get("checked") == "real",
        "partly": s.get("partly", ""),
        "why": PARTLY.get(s["id"], "") if s.get("partly") else "",
    } for s in SOURCE_INFO if s["id"] not in DAILY_SOURCES]
    read.sort(key=lambda x: (not x["used"], x["name"].lower()))
    return {"read": read, "unread": [{"name": name, "why": why} for why, names in UNREADABLE.items() for name in names]}


def reading():
    """The name of the tool whose logs are being read, or "" while they are still looked for: most tools are not there, and
    that is seen in no time."""
    name, since = _NOW
    return LABELS.get(name, "") if clock() - since > 0.5 else ""


def set_allow_ingest(enabled):
    global ALLOW_INGEST
    ALLOW_INGEST = bool(enabled)


def ensure_fresh(force=False, db_path=None):
    global _NOW
    failed = []
    if not ALLOW_INGEST and db_path is None:
        return failed
    key = "__default__" if db_path is None else str(Path(db_path).resolve())
    now = time.time()
    if not force and now - _LAST_INGEST.get(key, 0.0) < REFRESH_SECONDS:
        return failed
    with INGEST_LOCK:
        now = time.time()
        if not force and now - _LAST_INGEST.get(key, 0.0) < REFRESH_SECONDS:
            return failed
        sweep_copies()
        conn = open_db(db_path=db_path)
        try:
            keep_rows(conn)
            skipped = "SELECT coalesce(sum(v), 0) FROM meta WHERE k GLOB 'bad_records:*'"  # see utils.one_record
            for name, fn in INGESTORS:
                _NOW = (name, clock())
                try:
                    before = conn.execute(skipped).fetchone()[0]
                    result = fn(conn)
                    if isinstance(result, dict) and result.get("error"):
                        failed.append(name)
                        conn.rollback()
                        continue
                    conn.commit()
                    bad = conn.execute(skipped).fetchone()[0] - before
                    if bad:
                        print("Tally: %s skipped %d bad record(s)" % (name, bad), flush=True)
                except Exception:
                    failed.append(name)
                    conn.rollback()
                    print("Tally: %s ingest failed" % name, flush=True)
                    traceback.print_exc()
        finally:
            _NOW = ("", 0.0)
            conn.close()
        _LAST_INGEST[key] = time.time()
    return failed
