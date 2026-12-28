"""What the tools on this machine wrote down about how full their plans are (see tally.limits). Nobody is asked over the
network, and no login, key or cookie is opened."""

import json

from ..config import HOME
from ..db import meta_json
from ..limits import OLD, TOOLS, from_codex, merge, reading, remember, window
from .claude import discover_roots
from .utils import iso_ms, t3_userdata_dirs

CODEX = "codex_limits_v2:"  # and the folder
ODD = (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError, RecursionError)  # what these files may lead to


def keep_codex(kept, left, at):
    """`kept` with the limits of one more line of a log."""
    try:
        new = from_codex(left, at)
        return remember(kept, new) if new else kept
    except ODD:
        return kept


def _t3(path):
    """T3 Code asks for every account it knows and keeps the answers in a cache, one file for each."""
    body = json.loads(path.read_bytes())
    usage, label = body["usageLimits"], body["auth"].get("label")
    # Cursor's tool can be signed in to Grok.
    tool = TOOLS["grok"] if str(label).startswith("Grok") else TOOLS[body["driver"]]
    at = iso_ms(usage["checkedAt"])
    return [reading(tool, label, at, [
        window(w.get("label"), w.get("windowDurationMins"), w.get("usedPercent"), iso_ms(w.get("resetsAt")), at)
        for w in usage["windows"]])]


def _codexbar(path):
    """CodexBar keeps a history of each account for its charts: the last entry of each window counts."""
    found = []
    for rows in json.loads(path.read_bytes())["accounts"].values():
        windows = []
        for row in rows:
            scope = "Claude and GPT" if row["name"].startswith("antigravityClaudeGPT") else ""
            if (scope or row["name"] in ("session", "weekly", "monthly")) and row["entries"]:
                last = row["entries"][-1]
                at = iso_ms(last["capturedAt"])
                windows.append((at, window(scope, row["windowMinutes"], last["usedPercent"], iso_ms(last.get("resetsAt")), at)))
        newest = max((at for at, _ in windows), default=0)
        found.append(reading(TOOLS[path.stem], "", newest, [w for at, w in windows if newest - at < OLD]))
    return found


def _claude(path):
    """Claude Code keeps the last answer to /usage among its settings. Only that one entry of the file is decoded."""
    _, _, rest = path.read_text("utf-8", "replace").partition('"cachedUsageUtilization"')
    if not rest:
        return []
    kept = json.JSONDecoder().raw_decode(rest.lstrip(" \t\r\n:"))[0]
    at, usage = int(kept["fetchedAtMs"]), kept["utilization"]
    windows = [window("", minutes, usage[key].get("utilization"), iso_ms(usage[key].get("resets_at")), at)
               for key, minutes in (("five_hour", 300), ("seven_day", 10_080)) if usage.get(key)]
    for w in usage.get("limits") or ():
        name = ((w.get("scope") or {}).get("model") or {}).get("display_name")
        if name and w.get("group") == "weekly":
            windows.append(window(name, 10_080, w.get("percent"), iso_ms(w.get("resets_at")), at))
    return [reading(TOOLS["claude"], "", at, windows)]


def look(conn, now=None):
    """What this machine knows, and whether a file could not be read just now."""
    folders = [root.parent for root in discover_roots()]
    files = [(_t3, p) for d in t3_userdata_dirs(HOME) for p in sorted((d.parent / "caches").glob("*.json"))]
    files += [(_codexbar, p) for p in sorted((HOME / "Library/Application Support/com.steipete.codexbar/history").glob("*.json"))]
    files += [(_claude, HOME / ".claude.json" if d == HOME / ".claude" else d / ".claude.json") for d in folders]
    found, unread = [], False
    for (key,) in conn.execute("SELECT k FROM meta WHERE k LIKE ?", (CODEX + "%",)).fetchall():
        found += meta_json(conn, key) or []
    for read_one, path in files:
        try:
            found += read_one(path)
        except FileNotFoundError:
            pass
        except (OSError, json.JSONDecodeError):
            unread = True
        except ODD:  # these files belong to other programs, which may change them at any time
            pass
    return merge([x for x in found if x], now), unread


def read(conn, now=None):
    return look(conn, now)[0]
