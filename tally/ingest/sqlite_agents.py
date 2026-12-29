"""WAL-safe SQLite ingestors for Block Goose (`sessions.db`) and Hermes Agent (`state.db`)."""

import json
import os
import sqlite3
import tempfile
import traceback
from pathlib import Path

from ..config import HOME
from ..db import (
    COPY_PREFIX,
    amount,
    copy_sqlite_safe,
    insert_events,
    make_event,
    meta_json,
    meta_set_json,
    readonly_sqlite,
    upsert_sessions,
)
from .utils import (
    dedupe_paths, env_paths, file_signature, is_dsbot_temp_dir, iso_ms, one_record, platform_data_candidates,
    stated_total, timed, token_count,
)


def _goose_candidate_dbs(custom_db=None):
    if custom_db is not None:
        return [Path(custom_db).expanduser()]
    out = []
    for p in env_paths("TALLY_GOOSE_DB"):
        out.append(p)
    for root in env_paths("GOOSE_PATH_ROOT"):
        out.append(root / "sessions/sessions.db")
        out.append(root / "data/sessions/sessions.db")
    out.extend(platform_data_candidates("goose/sessions/sessions.db", HOME))
    out.extend(platform_data_candidates("Block/goose/data/sessions/sessions.db", HOME))
    return dedupe_paths(out)


def _hermes_candidate_dbs(custom_dbs=None):
    if custom_dbs is not None:
        raw = [custom_dbs] if isinstance(custom_dbs, (str, Path)) else list(custom_dbs)
        return dedupe_paths(raw)
    out = []
    for p in env_paths("TALLY_HERMES_DB"):
        out.append(p)
    homes = list(env_paths("HERMES_HOME"))
    homes.append(HOME / ".hermes")
    local_app = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local_app:
        homes.append(Path(local_app).expanduser() / "hermes")
    for h in dedupe_paths(homes):
        out.append(h / "state.db")
        prof_dir = h / "profiles"
        if prof_dir.is_dir():
            try:
                for psub in sorted(prof_dir.iterdir()):
                    cand = psub / "state.db"
                    if cand.is_file():
                        out.append(cand)
            except OSError:
                pass
    return dedupe_paths(out)


SOURCE_META = [
    {
        "id": "goose",
        "label": "Goose",
        "paths_fn": _goose_candidate_dbs,
        "missing": "无本地会话库",
        "missing_en": "No local sessions DB found",
    },
    {
        "id": "hermes",
        "label": "Hermes",
        "paths_fn": _hermes_candidate_dbs,
        "missing": "无本地状态库",
        "missing_en": "No local state DB found",
    },
]


def _pick_col(cols, *names, default_sql="0"):
    for n in names:
        if n in cols:
            return n
    return default_sql


def _take_back(conn, source, void, excluded):
    """Only what the database still holds can take something back: a session that says it counted nothing, or one that
    turns out to be a test run. A session that is gone was cleaned up, and what it spent stays counted."""
    conn.executemany("DELETE FROM events WHERE id=?", (("%s:%s" % (source, sid),) for sid in void + excluded))
    conn.executemany("DELETE FROM sessions WHERE source=? AND id=?", ((source, sid) for sid in excluded))


def _parse_goose_model(raw_cfg):
    if not raw_cfg:
        return "unknown"
    try:
        obj = json.loads(raw_cfg) if isinstance(raw_cfg, str) else raw_cfg
    except (ValueError, RecursionError):
        return "unknown"
    if isinstance(obj, dict):
        for k in ("model_name", "model", "name", "id"):
            v = obj.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return "unknown"


def ingest_goose(conn, db_path=None):
    """Ingest Block Goose `sessions/sessions.db` via WAL-safe snapshot."""
    target = next((p for p in _goose_candidate_dbs(db_path) if p.is_file()), None)
    if not target:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    try:
        sig = file_signature(target)
    except OSError:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    if meta_json(conn, "goose_sig_v2") == sig:
        return {"files": 1, "events": 0, "sessions": 0, "excluded": 0}

    try:
        with tempfile.TemporaryDirectory(prefix=COPY_PREFIX % os.getpid()) as td:
            snap = Path(td) / "copy.db"
            copy_sqlite_safe(target, snap, timeout=5)
            src = readonly_sqlite(snap, timeout=5)
            try:
                tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "sessions" not in tables:
                    return {"files": 1, "events": 0, "sessions": 0, "excluded": 0}
                cols = {r[1] for r in src.execute("PRAGMA table_info(sessions)")}
                if "id" not in cols:
                    return {"files": 1, "events": 0, "sessions": 0, "excluded": 0}
                sql = (
                    "SELECT id, "
                    "%(name)s AS s_name, %(desc)s AS s_desc, %(wd)s AS s_wd, "
                    "%(ts)s AS s_ts, %(prov)s AS s_prov, %(mcfg)s AS s_mcfg, "
                    "%(ain)s AS s_in, %(aout)s AS s_out, %(acr)s AS s_cr, %(acw)s AS s_cw, %(total)s AS s_total, "
                    "%(cost)s AS s_cost "
                    "FROM sessions"
                ) % {
                    "name": _pick_col(cols, "name", default_sql="''"),
                    "desc": _pick_col(cols, "description", default_sql="''"),
                    "wd": _pick_col(cols, "working_dir", "cwd", default_sql="''"),
                    "ts": _pick_col(cols, "updated_at", "created_at", default_sql="''"),
                    "prov": _pick_col(cols, "provider_name", "provider", default_sql="''"),
                    "mcfg": _pick_col(cols, "model_config_json", "model", default_sql="''"),
                    "ain": (
                        "COALESCE(accumulated_input_tokens, input_tokens, 0)"
                        if {"accumulated_input_tokens", "input_tokens"} <= cols
                        else _pick_col(cols, "accumulated_input_tokens", "input_tokens")
                    ),
                    "aout": (
                        "COALESCE(accumulated_output_tokens, output_tokens, 0)"
                        if {"accumulated_output_tokens", "output_tokens"} <= cols
                        else _pick_col(cols, "accumulated_output_tokens", "output_tokens")
                    ),
                    "acr": (
                        "COALESCE(accumulated_cache_read_tokens, cache_read_tokens, 0)"
                        if {"accumulated_cache_read_tokens", "cache_read_tokens"} <= cols
                        else _pick_col(cols, "accumulated_cache_read_tokens", "cache_read_tokens")
                    ),
                    "acw": (
                        "COALESCE(accumulated_cache_write_tokens, cache_write_tokens, 0)"
                        if {"accumulated_cache_write_tokens", "cache_write_tokens"} <= cols
                        else _pick_col(cols, "accumulated_cache_write_tokens", "cache_write_tokens")
                    ),
                    "total": (
                        "COALESCE(accumulated_total_tokens, total_tokens, 0)"
                        if {"accumulated_total_tokens", "total_tokens"} <= cols
                        else _pick_col(cols, "accumulated_total_tokens", "total_tokens")
                    ),
                    "cost": _pick_col(cols, "accumulated_cost", "cost", default_sql="NULL"),
                }
                rows = src.execute(sql).fetchall()
            finally:
                src.close()
    except (OSError, sqlite3.Error):
        traceback.print_exc()
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0, "error": True}

    events = []
    sess_rows = []
    void, excluded = [], []
    for r in rows:
        with one_record(conn, "goose"):
            sid = str(r["id"] or "").strip()
            if not sid:
                continue
            wd = str(r["s_wd"] or "").strip()
            if is_dsbot_temp_dir(wd):
                excluded.append(sid)
                continue
            inp, out, cr, cw = (token_count(r[k]) for k in ("s_in", "s_out", "s_cr", "s_cw"))
            total = stated_total(r["s_total"])
            # Goose states input with both cache shares in it, and a total of input and output. Only a row whose total says
            # just that is taken so: an older or unknown one, with no total or one that counts the cache besides, stays.
            if total == inp + out and cr + cw <= inp:
                inp -= cr + cw
            cost = None
            if r["s_cost"] is not None:
                try:
                    cv = float(r["s_cost"])
                    if cv > 0:
                        cost = cv
                except (TypeError, ValueError):
                    pass
            if not (inp or out or cr or cw or cost is not None):
                void.append(sid)
                continue
            raw_mcfg = r["s_mcfg"]
            model = _parse_goose_model(raw_mcfg) if (isinstance(raw_mcfg, str) and raw_mcfg.lstrip().startswith("{")) else (str(raw_mcfg or "").strip() or "unknown")
            prov = str(r["s_prov"] or "goose").strip().lower() or "goose"
            title = str(r["s_name"] or r["s_desc"] or "").strip()
            ts_ms = iso_ms(r["s_ts"])
            events.append(
                timed(make_event(
                    "goose:%s" % sid, "goose", sid, "Goose", prov, model, "session",
                    ts_ms, inp, cr, cw, out, reported_cost=cost,
                ))
            )
            sess_rows.append(("goose", sid, title, wd))

    _take_back(conn, "goose", void, excluded)
    insert_events(conn, events)
    upsert_sessions(conn, sess_rows)
    meta_set_json(conn, "goose_sig_v2", sig)
    return {"files": 1, "events": len(events), "sessions": len(sess_rows), "excluded": 0}


def ingest_hermes(conn, db_paths=None):
    """Ingest Nous Hermes Agent `state.db` (default + named profiles) via WAL-safe snapshot."""
    targets = [p for p in _hermes_candidate_dbs(db_paths) if p.is_file()]
    if not targets:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}

    combined_sig = []
    for t in targets:
        try:
            combined_sig.append([str(t)] + file_signature(t))
        except OSError:
            continue
    if not combined_sig:
        return {"files": 0, "events": 0, "sessions": 0, "excluded": 0}
    if meta_json(conn, "hermes_sig_v2") == combined_sig:
        return {"files": len(targets), "events": 0, "sessions": 0, "excluded": 0}

    events = []
    sess_rows = []
    void, excluded = [], []
    for target in targets:
        prof_prefix = ""
        if target.parent.parent.name == "profiles":
            prof_prefix = target.parent.name + ":"
        try:
            with tempfile.TemporaryDirectory(prefix=COPY_PREFIX % os.getpid()) as td:
                snap = Path(td) / "copy.db"
                copy_sqlite_safe(target, snap, timeout=5)
                src = readonly_sqlite(snap, timeout=5)
                try:
                    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if "sessions" not in tables:
                        continue
                    cols = {r[1] for r in src.execute("PRAGMA table_info(sessions)")}
                    id_col = _pick_col(cols, "id", "session_id", default_sql="")
                    if not id_col:
                        continue
                    sql = (
                        "SELECT %(id)s AS sid, %(title)s AS s_title, %(cwd)s AS s_cwd, "
                        "%(model)s AS s_model, %(ts)s AS s_ts, "
                        "%(inp)s AS s_in, %(out)s AS s_out, "
                        "%(cr)s AS s_cr, %(cw)s AS s_cw, %(cost)s AS s_cost, %(paid)s AS s_paid, %(status)s AS s_status "
                        "FROM sessions"
                    ) % {
                        "id": id_col,
                        "title": _pick_col(cols, "title", "name", default_sql="''"),
                        "cwd": _pick_col(cols, "cwd", "working_dir", default_sql="''"),
                        "model": _pick_col(cols, "model", default_sql="'unknown'"),
                        "ts": _pick_col(cols, "started_at", "created_at", "updated_at", default_sql="0"),
                        "inp": _pick_col(cols, "input_tokens", "prompt_tokens"),
                        "out": _pick_col(cols, "output_tokens", "completion_tokens"),
                        "cr": _pick_col(cols, "cache_read_tokens"),
                        "cw": _pick_col(cols, "cache_write_tokens"),
                        "cost": _pick_col(cols, "estimated_cost_usd", "estimated_cost", "cost_usd", "cost", default_sql="NULL"),
                        "paid": _pick_col(cols, "actual_cost_usd", default_sql="NULL"),
                        "status": _pick_col(cols, "cost_status", default_sql="''"),
                    }
                    rows = src.execute(sql).fetchall()
                finally:
                    src.close()
        except (OSError, sqlite3.Error):
            traceback.print_exc()
            return {"files": 0, "events": 0, "sessions": 0, "excluded": 0, "error": True}

        for r in rows:
            with one_record(conn, "hermes"):
                raw_sid = str(r["sid"] or "").strip()
                if not raw_sid:
                    continue
                cwd = str(r["s_cwd"] or "").strip()
                if is_dsbot_temp_dir(cwd):
                    excluded.append(prof_prefix + raw_sid)
                    continue
                # `reasoning_tokens` is a share of output_tokens, as Hermes totals them: it is not added.
                inp, out, cr, cw = (token_count(r[k]) for k in ("s_in", "s_out", "s_cr", "s_cw"))
                cost = None
                if r["s_cost"] is not None:
                    try:
                        cv = float(r["s_cost"])
                        if cv > 0:
                            cost = cv
                    except (TypeError, ValueError):
                        pass
                paid = amount(r["s_paid"])  # 0 is an amount only where Hermes says it is the actual one
                if paid is not None and (paid or r["s_status"] == "actual"):
                    cost = paid
                if not (inp or out or cr or cw or cost is not None):
                    void.append(prof_prefix + raw_sid)
                    continue
                sid = prof_prefix + raw_sid
                title = str(r["s_title"] or "").strip()
                model = str(r["s_model"] or "unknown").strip() or "unknown"
                ts_ms = iso_ms(r["s_ts"])
                events.append(
                    timed(make_event(
                        "hermes:%s" % sid, "hermes", sid, "Hermes", "hermes", model,
                        "session", ts_ms, inp, cr, cw, out, reported_cost=cost,
                    ))
                )
                sess_rows.append(("hermes", sid, title, cwd))

    _take_back(conn, "hermes", void, excluded)
    insert_events(conn, events)
    upsert_sessions(conn, sess_rows)
    meta_set_json(conn, "hermes_sig_v2", combined_sig)
    return {"files": len(targets), "events": len(events), "sessions": len(sess_rows), "excluded": 0}


def ingest(conn):
    """Run Goose and Hermes SQLite ingestors."""
    r1 = ingest_goose(conn)
    r2 = ingest_hermes(conn)
    return {k: r1[k] + r2[k] for k in ("files", "events", "sessions", "excluded")}
