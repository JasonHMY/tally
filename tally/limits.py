"""How full the windows of each plan are (5 hours, a week, a month) and when they start again.

What a tool wrote down itself is read in ingest.plans. Nothing that names an account is kept or sent: of its words only
those that plans and models are made of, and two accounts are told apart by when their week starts again.
"""

import functools
import json
import re
import time

from .config import PRICES_PATH

MINUTE = 60_000
DAY = 24 * 60 * MINUTE
SLACK = 10 * MINUTE  # two tools say the same moment a little differently
OLD = 6 * 60 * MINUTE  # a plan that somebody uses is heard of more often
GONE = 7 * DAY  # not heard of for so long, an account is not in use any more
MOST = 12  # windows of one plan
WEEKS = 8  # that were broken off, and accounts, that are remembered
LATE = 60 * MINUTE  # a long call logs at its end what it was told at its start
TOOLS = {  # as T3 Code and CodexBar call them
    "claudeAgent": ("anthropic", "Claude"), "claude": ("anthropic", "Claude"), "codex": ("openai", "Codex"),
    "antigravity": ("google", "Antigravity"), "gemini": ("google", "Gemini"), "grok": ("xai", "Grok"),
    "cursor": ("cursor", "Cursor"), "githubCopilot": ("github", "Copilot"), "copilot": ("github", "Copilot"),
}
ORDER = ("anthropic", "openai", "google", "xai")
_PLANS = set("free go plus pro max ultra lite team business enterprise edu education premium standard heavy supergrok individual student".split())
_FILLER = {"claude", "chatgpt", "codex", "google", "ai", "cursor", "grok", "github", "copilot", "subscription", "plan"}


@functools.cache
def _models():
    known = json.loads(PRICES_PATH.read_bytes())
    names = " ".join([*known["models"], *known["aliases"], *(name for _, name in TOOLS.values())]).lower()
    return {"and", "models", *re.findall("[a-z]+", names)}


def _made_of(parts, words, number, digits):
    """Whether it is a name out of these words, with numbers of a few digits in all after the first of them."""
    odd = [p for p in parts if p.lower() not in words]
    return not odd or (parts[0] not in odd and all(re.fullmatch(number, p, re.I | re.A) for p in odd)
                       and len(re.findall("[0-9]", "".join(odd))) <= digits)


def plan_name(label):
    """"Claude Max 20x Subscription" is Max 20x. With a word in it that no plan is called by, it says nothing."""
    words = [w for w in str(label or "").split() if w.lower() not in _FILLER]
    words = [w.capitalize() if w.isalpha() and w.islower() else w for w in words]
    return " ".join(words) if len(words) < 4 and _made_of(words, _PLANS, "[0-9]+x?", 2) else ""


def scope_name(label):
    """"Claude and GPT weekly" is about Claude and GPT, "Weekly" about everything: "". None: a word that no model is called by."""
    words = str(label or "").split()
    while words and words[-1].lower() in ("session", "weekly", "monthly", "overall", "limit"):
        words.pop()
    parts = [p for w in words for p in w.split("-")]
    return " ".join(words) if len(parts) < 7 and _made_of(parts, _models(), r"[a-z]?[0-9]+(\.[0-9]+)?", 3) else None


def _whole(value, low, high):
    return type(value) is int and low <= value <= high


def _moment(value, now):
    return _whole(value, 1672531200000, now)


def window(scope, minutes, used, resets, at):
    """None when it makes no sense. `resets` is None as well when the window only starts with the next call."""
    scope = scope_name(scope)
    if scope is None or not _whole(minutes, 1, 527_040) or type(used) not in (int, float) or used != used:
        return None
    if resets and not used and abs(resets - at - minutes * MINUTE) < SLACK / 2:
        resets = None
    if resets and not _moment(resets, at + 400 * DAY):
        return None
    return {"scope": scope, "minutes": minutes, "used": round(min(100, max(0, used)), 1), "resets": resets or None}


def reading(tool, plan, at, windows):
    """What was heard of one account at one moment, or None."""
    windows = list({length(w): w for w in windows if w}.values())[:MOST]  # each once: two names can come to the same
    if not windows or not _moment(at, time.time() * 1000 + DAY):
        return None
    return {"provider": tool[0], "name": tool[1], "plan": plan_name(plan), "at": at, "windows": windows}


def received(plan, now):
    """A reading from another machine, by the same rules. Not one at all: ValueError. Of a tool nobody knows here: None."""
    if not isinstance(plan, dict) or plan.keys() - {"seat", "before"} != {"provider", "name", "plan", "at", "windows"}:
        raise ValueError
    windows, before = plan["windows"], plan.get("before", [])
    if not (_whole(plan.get("seat", 1), 1, 99) and isinstance(before, list) and len(before) <= WEEKS
            and all(isinstance(x, list) and len(x) == 2 and all(_moment(t, now + 400 * DAY) for t in x) for x in before)):
        raise ValueError
    if not (_moment(plan["at"], now + DAY) and isinstance(plan["plan"], str) and isinstance(windows, list) and 1 <= len(windows) <= MOST):
        raise ValueError
    for w in windows:
        if not (isinstance(w, dict) and w.keys() - {"at"} == {"scope", "minutes", "used", "resets"} and isinstance(w["scope"], str)
                and _moment(w.get("at", plan["at"]), plan["at"])
                and _whole(w["minutes"], 1, 527_040) and type(w["used"]) in (int, float) and 0 <= w["used"] <= 100
                and (w["resets"] is None or _moment(w["resets"], now + 400 * DAY))):
            raise ValueError
    if (plan["provider"], plan["name"]) not in TOOLS.values():
        return None
    windows = [(w, window(w["scope"], w["minutes"], w["used"], w["resets"], _read(plan, w))) for w in windows]
    new = reading((plan["provider"], plan["name"]), plan["plan"], plan["at"], [_dated(x, _read(plan, w), plan["at"]) for w, x in windows if x])
    return new and {**new, **{k: plan[k] for k in ("seat", "before") if k in plan}}


def from_codex(left, at):
    """The `rate_limits` that Codex logs with every call."""
    windows = [window("" if left.get("limit_id") in (None, "codex") else left.get("limit_name") or left["limit_id"],
                      w.get("window_minutes"), w.get("used_percent"), int(w.get("resets_at") or 0) * 1000, at)
               for w in (left.get("primary"), left.get("secondary")) if w]
    return reading(TOOLS["codex"], left.get("plan_type"), at, windows)


def remember(kept, new):
    """The newest reading of each account and kind. A folder of logs has several of them after signing in as somebody else."""
    old = next((x for x in kept if _kind(x) == _kind(new) and _same(x, new)), None)
    if old and old["at"] >= new["at"]:
        return kept
    running = [x for x in kept if x is not old and any(_end(x, w) > new["at"] for w in x["windows"])]
    return sorted([*running, new], key=lambda x: -x["at"])[:WEEKS]


def follow(kept):
    """The readings of one folder, without the weeks that were broken off: a provider sometimes starts one early. A folder is
    signed in to one account at a time. So a week that only began when another one was heard of for the last time follows it,
    and one that was running by then is somebody else's. Only within one folder: elsewhere both can be true at once.

    `before` says when those weeks would have ended, and until when they can have been heard of."""
    accounts = []  # for each its weeks, the last one first
    for x in sorted(kept, key=_began, reverse=True):
        weeks = next((weeks for weeks in accounts if _follows(weeks[-1], x)), None)
        if weeks:
            weeks.append(x)
        else:
            accounts.append([x])
    found = []
    for new, *old in accounts:
        before = _ended(([longest(x)["resets"], _began(after) + LATE] for after, x in zip([new, *old], old)), new["at"])
        found.append({**new, "before": before} if before else new)
    return found


def _follows(new, old):
    a, b = longest(new), longest(old)
    return (_tool(new) == _tool(old) and _alike(new, old) and length(a) == length(b) and a["resets"] and b["resets"]
            and _began(new) >= old["at"] - LATE)


def _ended(weeks, now):
    """Those that would still be running, each once."""
    found = []
    for end, until in sorted(x for x in weeks if x[0] > now):
        if found and end - found[-1][0] <= SLACK:
            found[-1][1] = min(found[-1][1], until)
        else:
            found.append([end, until])
    return found[-WEEKS:]


def length(w):
    return w["minutes"], not w["scope"], w["scope"]


def longest(x):
    return max(x["windows"], key=length)


def _began(x):
    w = longest(x)
    return w["resets"] - w["minutes"] * MINUTE if w["resets"] else x["at"]


def _read(x, w):
    """When a window was read, which may be longer ago than another one of the same account."""
    return w.get("at", x["at"])


def _end(x, w):
    """When a window is over. One that has not started: when it would be, had it started then."""
    return w["resets"] or _read(x, w) + w["minutes"] * MINUTE


def _dated(w, read, at):
    return {**w, "at": read} if read < at else {k: v for k, v in w.items() if k != "at"}


def _kind(x):
    return {length(w) for w in x["windows"]}


def _tool(x):
    return x["provider"], x["name"]  # one company can have two tools, each with a plan of its own


def _alike(a, b):
    """Max and Max 20x may be the same plan, Max and Pro are not."""
    a, b = (set(x["plan"].lower().split()) for x in (a, b))
    return a <= b or b <= a


def _same(a, b):
    """Whether two readings are of one account: the longest window that both have starts again at the same time."""
    if _tool(a) != _tool(b) or not _alike(a, b):
        return False
    ends = [{length(w): (w["resets"], _read(x, w)) for w in x["windows"]} for x in (a, b)]
    most = max(ends[0].keys() & ends[1].keys(), default=None)
    if not most:
        return True
    ends = [x[most] for x in ends]
    (first, asked), (second, _) = ends if ends[1][0] else ends[::-1]
    if first and second:
        return abs(first - second) <= SLACK
    # One that had not started: it has since, if the other one started later than that was read.
    return not second or second - most[0] * MINUTE >= asked - SLACK


def _join(x, new, now):
    """Adds to an account what another reading says of it. The newest number of each window counts."""
    windows = {}
    for read, w in sorted(((_read(r, w), w) for r in (new, x) for w in r["windows"]), key=lambda pair: pair[0]):
        windows[length(w)] = read, w
    x["at"] = max(x["at"], *(read for read, _ in windows.values()))
    x["windows"] = [_dated(w, read, x["at"]) for read, w in windows.values()]
    if before := _ended([*x.get("before", ()), *new.get("before", ())], now):
        x["before"] = before
    if seat := max(x.get("seat", 0), new.get("seat", 0)):  # a machine that has fewer of them counts less far
        x["seat"] = seat


def _broken_off(accounts):
    """An account, a week before its own that stands there as an account too, and until when that can have been heard of."""
    for new in accounts:
        a = longest(new)
        for end, until in new.get("before", ()):
            for old in accounts:
                b = longest(old)
                if (old is not new and _tool(old) == _tool(new) and _alike(old, new) and length(a) == length(b)
                        and b["resets"] and abs(b["resets"] - end) <= SLACK and _read(old, b) <= until):
                    return new, old, until
    return None


def merge(readings, now=None):
    """One entry for each account, however many tools and machines know it. The newest number of each window counts.

    Where no reading knows of the other one's week (`before`), nothing says for sure whether two with different times are two
    accounts, or one whose week was started again early or whose plan was changed. So both are shown, but the older one no
    longer than a day."""
    now = now or time.time() * 1000
    accounts = []
    for new in sorted(readings, key=lambda x: -x["at"]):
        new = {**new, "windows": [w for w in new["windows"] if _end(new, w) > now]}
        if not new["windows"] or now - new["at"] > GONE:
            continue
        known = next((x for x in accounts if _same(x, new)), None)
        if known:
            _join(known, new, now)
            known["plan"] = max(known["plan"], new["plan"], key=len)
        else:
            accounts.append(new)
    # Only now, when all that was said of each week is together: another tool may know its plan, or have heard of it since.
    while found := _broken_off(accounts):
        new, old, until = found
        accounts = [x for x in accounts if x is not old]
        _join(new, {**old, "windows": [w for w in old["windows"] if _read(old, w) > until]}, now)
    accounts.sort(key=lambda x: -x["at"])
    accounts = [x for i, x in enumerate(accounts) if now - x["at"] <= DAY or _tool(x) not in map(_tool, accounts[:i])]
    for x in accounts:
        x["windows"] = sorted(x["windows"], key=lambda w: (w["scope"], w["minutes"]))[:MOST]
    rank = {provider: i for i, provider in enumerate(ORDER)}

    def turn(x):  # at what time of its week it starts again: two that look the same keep their places from week to week
        w = max(x["windows"], key=lambda w: w["minutes"])
        return (w["resets"] or 0) % (w["minutes"] * MINUTE)

    return sorted(accounts, key=lambda x: (rank.get(x["provider"], len(ORDER)), *_tool(x), x.get("seat", 100), x["plan"], turn(x)))
