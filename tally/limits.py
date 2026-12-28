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
    windows = [w for w in windows if w][:MOST]
    if not windows or not _moment(at, time.time() * 1000 + DAY):
        return None
    return {"provider": tool[0], "name": tool[1], "plan": plan_name(plan), "at": at, "windows": windows}


def received(plan, now):
    """A reading from another machine, by the same rules. Not one at all: ValueError. Of a tool nobody knows here: None."""
    if not isinstance(plan, dict) or plan.keys() != {"provider", "name", "plan", "at", "windows"}:
        raise ValueError
    windows = plan["windows"]
    if not (_moment(plan["at"], now + DAY) and isinstance(plan["plan"], str) and isinstance(windows, list) and 1 <= len(windows) <= MOST):
        raise ValueError
    for w in windows:
        if not (isinstance(w, dict) and w.keys() == {"scope", "minutes", "used", "resets"} and isinstance(w["scope"], str)
                and _whole(w["minutes"], 1, 527_040) and type(w["used"]) in (int, float) and 0 <= w["used"] <= 100
                and (w["resets"] is None or _moment(w["resets"], now + 400 * DAY))):
            raise ValueError
    if (plan["provider"], plan["name"]) not in TOOLS.values():
        return None
    return reading((plan["provider"], plan["name"]), plan["plan"], plan["at"],
                   [window(w["scope"], w["minutes"], w["used"], w["resets"], plan["at"]) for w in windows])


def from_codex(left, at):
    """The `rate_limits` that Codex logs with every call."""
    windows = [window("" if left.get("limit_id") in (None, "codex") else left.get("limit_name") or left["limit_id"],
                      w.get("window_minutes"), w.get("used_percent"), int(w.get("resets_at") or 0) * 1000, at)
               for w in (left.get("primary"), left.get("secondary")) if w]
    return reading(TOOLS["codex"], left.get("plan_type"), at, windows)


def remember(kept, new):
    """The newest reading of each account and kind. A folder of logs has several of them after signing in as somebody else."""
    kind = lambda x: {w["scope"] for w in x["windows"]}
    old = next((x for x in kept if kind(x) == kind(new) and _same(x, new)), None)
    if old and old["at"] >= new["at"]:
        return kept
    return sorted([x for x in kept if x is not old] + [new], key=lambda x: -x["at"])[:8]


def _tool(x):
    return x["provider"], x["name"]  # one company can have two tools, each with a plan of its own


def _same(a, b):
    """Whether two readings are of one account: the longest window that both have starts again at the same time."""
    if _tool(a) != _tool(b):
        return False
    plans = [set(x["plan"].lower().split()) for x in (a, b)]
    if not (plans[0] <= plans[1] or plans[1] <= plans[0]):  # Max and Max 20x may be the same plan, Max and Pro are not
        return False
    ends = [{(w["minutes"], not w["scope"], w["scope"]): w["resets"] for w in x["windows"]} for x in (a, b)]
    both = ends[0].keys() & ends[1].keys()
    if not both:
        return True
    longest = max(both)
    ends = [x[longest] for x in ends]
    if None not in ends:
        return abs(ends[0] - ends[1]) <= SLACK
    # One that had not started: it has since, if the other one started later than that was read.
    return ends == [None, None] or max(ends, key=bool) - longest[0] * MINUTE >= (a if ends[0] is None else b)["at"] - SLACK


def merge(readings, now=None):
    """One entry for each account, however many tools and machines know it. The newest number of each window counts.

    Nothing says for sure whether two readings with different times are two accounts, or one whose week was started again
    early or whose plan was changed. So both are shown, but the older one no longer than a day."""
    now = now or time.time() * 1000
    accounts = []
    for new in sorted(readings, key=lambda x: -x["at"]):
        windows = [w for w in new["windows"] if (w["resets"] or new["at"] + w["minutes"] * MINUTE) > now]
        if not windows or now - new["at"] > GONE:
            continue
        new = {**new, "windows": windows}
        known = next((x for x in accounts if _same(x, new)), None)
        if known:
            have = {(w["scope"], w["minutes"]) for w in known["windows"]}
            known["windows"] += [w for w in windows if (w["scope"], w["minutes"]) not in have]
            known["plan"] = max(known["plan"], new["plan"], key=len)
        elif now - new["at"] <= DAY or not any(_tool(x) == _tool(new) for x in accounts):
            accounts.append(new)
    for x in accounts:
        x["windows"] = sorted(x["windows"], key=lambda w: (w["scope"], w["minutes"]))[:MOST]
    rank = {provider: i for i, provider in enumerate(ORDER)}

    def turn(x):  # at what time of its week it starts again: two that look the same keep their places from week to week
        longest = max(x["windows"], key=lambda w: w["minutes"])
        return (longest["resets"] or 0) % (longest["minutes"] * MINUTE)

    return sorted(accounts, key=lambda x: (rank.get(x["provider"], len(ORDER)), *_tool(x), x["plan"], turn(x)))
