"""What the tools on this machine wrote down about how full their plans are (see tally.limits). Nobody is asked over the
network, and no login, key or cookie is opened."""

import json
import re
from itertools import groupby

from ..config import HOME
from ..db import meta_json
from ..limits import OLD, TOOLS, follow, from_codex, length, longest, merge, reading, remember, window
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
    """T3 Code asks for every account it knows and keeps the answers in a cache, one file for each: `claudeAgent`, then
    `claudeAgent_claude_2` and so on. The seat is the place in that order, whatever is left and whenever it starts again."""
    body = json.loads(path.read_bytes())
    usage, label = body["usageLimits"], body["auth"].get("label")
    # Cursor's tool can be signed in to Grok.
    tool = TOOLS["grok"] if str(label).startswith("Grok") else TOOLS[body["driver"]]
    at = iso_ms(usage["checkedAt"])
    found = reading(tool, label, at, [
        window(w.get("label"), w.get("windowDurationMins"), w.get("usedPercent"), iso_ms(w.get("resetsAt")), at)
        for w in usage["windows"]])
    alike = (p.stem for p in path.parent.glob("*.json") if p.stem.partition("_")[0] == path.stem.partition("_")[0])
    place = sorted(alike, key=lambda name: re.sub("[0-9]+", lambda x: x[0].zfill(9), name)).index(path.stem)
    return [found and {**found, "seat": min(99, place + 1)}]


def _history(row, scope):
    """What an account last said of one of its windows, from the last entry before each new time: see `follow`."""
    kept = []
    for _, run in groupby(row["entries"], key=lambda x: x.get("resetsAt")):
        *_, last = run
        try:
            at = iso_ms(last["capturedAt"])
            found = reading(TOOLS["codex"], "", at, [window(scope, row["windowMinutes"], last["usedPercent"], iso_ms(last.get("resetsAt")), at)])
        except ODD:
            continue
        if found:
            kept = remember(kept, found)
    return max(follow(kept), key=lambda x: x["at"], default=None)


def _codexbar(path):
    """CodexBar keeps a history of each account for its charts: the last entry of each window counts."""
    found = []
    for rows in json.loads(path.read_bytes())["accounts"].values():
        said = []
        for row in rows:
            scope = "Claude and GPT" if row["name"].startswith("antigravityClaudeGPT") else ""
            if scope or row["name"] in ("session", "weekly", "monthly"):
                said.append(_history(row, scope))
        said = [x for x in said if x]
        newest = max((x["at"] for x in said), default=0)
        said = [x for x in said if newest - x["at"] < OLD]
        new = reading(TOOLS[path.stem], "", newest, [{**x["windows"][0], **({"at": x["at"]} if x["at"] < newest else {})} for x in said])
        before = new and max(said, key=lambda x: length(longest(x))).get("before")
        found.append({**new, "before": before} if before else new)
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
        found += follow(meta_json(conn, key) or [])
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
