"""SQL aggregation, DST-safe time bucketing, insights, and API payload builders."""

import datetime as dt
import os
import re
import time
import unicodedata

from .config import (
    BEIJING_MS,
    DEVICE_BY_ID,
    DEVICES,
    by_the_day,
    canonical_model,
    cost_of,
    currencies_of,
    effort_of,
    exact_name,
    get_prices,
    infer_provider,
    is_variant_fingerprint,
    change_moments,
    known_model,
    listed_price,
    long_steps,
    model_label,
    model_rates,
    moment,
    off_peak,
    peak_times,
    price_for,
    price_names,
    rate_of,
    speed_of,
    steps_of,
    two_caches,
    subscription_by_id,
    subscription_of,
    zone,
    zone_clock_dt,
    zone_id,
    zone_ms,
    zone_now,
    zone_offset,
)
from .db import meta_get
from .ingest import SOURCE_INFO
from .projects import project_key, project_label, project_path

TYPES = ("input", "cache_write", "cache_read", "output")

CONTEXT_BRACKETS = (("lt32k", 32000), ("32k_100k", 100000), ("100k_200k", 200000), ("200k_400k", 400000), ("400k_600k", 600000))

CONTEXT_SQL = "((input+cache_read+cache_write)*1.0/calls)"
# The prompt by which a row's price step is found. A session's total, or a row of several calls, says nothing about how
# long each prompt was: it gets the base price.
STEP_SQL = "(CASE WHEN kind='session' OR calls>1 THEN 0 ELSE input+cache_read+cache_write END)"
# config.speed_of, for rows added up in SQL
UNMARKED_SQL = "substr(raw_model,-1) NOT IN (']','t','T','x','X','y','Y')"  # nearly every row: one cheap test
SPEED_SQL = (
    "CASE WHEN " + UNMARKED_SQL + " THEN '' "
    "WHEN raw_model LIKE '%[ultrafast]' THEN 'ultrafast' WHEN raw_model LIKE '%[fast]' THEN 'fast' "
    "WHEN raw_model LIKE '%[flex]' THEN 'flex' "
    "WHEN model NOT LIKE 'claude-%' AND model NOT LIKE 'gpt-%' THEN '' "
    "WHEN raw_model LIKE '%-ultrafast' OR raw_model LIKE '% ultrafast' THEN 'ultrafast' "
    "WHEN raw_model LIKE '%-fast' OR raw_model LIKE '% fast' THEN 'fast' "
    "WHEN model NOT LIKE 'gpt-%' THEN '' "
    "WHEN raw_model LIKE '%-flex' OR raw_model LIKE '% flex' THEN 'flex' "
    "WHEN raw_model LIKE '%-priority' OR raw_model LIKE '% priority' THEN 'fast' ELSE '' END"
)

BUCKET_SQL = {
    "day": "date(time/1000,'unixepoch','localtime')",
    "hour": "strftime('%Y-%m-%d %H', time/1000,'unixepoch','localtime')",
    "session": "session",
    "device": "device",
    "name": "raw_model || char(10) || fingerprint",
    None: "''",
}

HOUR_MS = 3_600_000
# When the day began in Beijing in which a row is, by which a price in yuan is converted. Reckoned, not spelled out.
BEIJING_DAY_SQL = "((time+%d)/86400000*86400000-%d)" % (BEIJING_MS, BEIJING_MS)
HALF_HOUR_MS = HOUR_MS // 2
AGAIN = "+"  # after the hour in a bar's key, where the page and the apps do not look
DAY_MS = 24 * HOUR_MS
FIRST_MS = 1672531200000  # 2023: the hub takes no older call, see hub.valid_event
BRACKET_SQL = (  # nothing asks for it any more, but the table of hours has the column
    "CASE " + "".join("WHEN %s < %d THEN '%s' " % (CONTEXT_SQL, high, name) for name, high in CONTEXT_BRACKETS)
    + "ELSE 'gt600k' END"
)
TOKEN_SQL = (
    "SUM(calls) AS n, SUM(input) AS i, SUM(cache_read) AS cr, SUM(cache_write) AS cw, "
    "SUM(cache_write_1h) AS cw1, SUM(output) AS o, SUM(COALESCE(reported_cost, 0.0)) AS rc"
)
DETAIL_SQL = (
    "MIN(time) AS t0, MAX(time) AS t1, MAX(" + CONTEXT_SQL + ") AS ctx, "
    "SUM(CASE WHEN duration_ms IS NOT NULL AND duration_ms > 0 AND output > 0 THEN 1 ELSE 0 END) AS dur_n, "
    "SUM(CASE WHEN duration_ms IS NOT NULL AND duration_ms > 0 AND output > 0 THEN duration_ms ELSE 0 END) AS dur_ms, "
    "SUM(CASE WHEN duration_ms IS NOT NULL AND duration_ms > 0 AND output > 0 THEN output ELSE 0 END) AS dur_out, "
    "SUM(CASE WHEN ttft_ms IS NOT NULL AND ttft_ms > 0 THEN 1 ELSE 0 END) AS ttft_n, "
    "SUM(CASE WHEN ttft_ms IS NOT NULL AND ttft_ms > 0 THEN ttft_ms ELSE 0 END) AS ttft_ms, "
    "SUM(CASE WHEN duration_ms IS NOT NULL AND ttft_ms IS NOT NULL AND output > 0 "
    "AND (duration_ms - ttft_ms) >= 50 AND ttft_ms * 20 < duration_ms * 19 "
    "THEN (duration_ms - ttft_ms) ELSE 0 END) AS dec_ms, "
    "SUM(CASE WHEN duration_ms IS NOT NULL AND ttft_ms IS NOT NULL AND output > 0 "
    "AND (duration_ms - ttft_ms) >= 50 AND ttft_ms * 20 < duration_ms * 19 "
    "THEN output ELSE 0 END) AS dec_out "
)
HOURLY_TOKENS = ", ".join("SUM(%s) AS %s" % (k, k) for k in ("n", "i", "cr", "cw", "cw1", "o", "rc"))
HOURLY_DETAIL = (
    "MIN(t0) AS t0, MAX(t1) AS t1, MAX(ctx) AS ctx, "
    "SUM(dur_n) AS dur_n, SUM(dur_ms) AS dur_ms, SUM(dur_out) AS dur_out, "
    "SUM(ttft_n) AS ttft_n, SUM(ttft_ms) AS ttft_ms, SUM(dec_ms) AS dec_ms, SUM(dec_out) AS dec_out"
)


def by_model(has, column, none, otherwise, models=None):
    """SQL for a column that only some prices need, so that the other models are not cut apart by it: `column(x)` for the
    names with has(price) == x, `none` for those with nothing, `otherwise` for every other name. The names are those of
    the price list. With `models`, the names the rows have, only those that need the column are tested for, and there is
    no other name: most rows need one short test or none."""
    if models is None:
        priced = price_names()
    else:
        priced = {name: listed_price(name) for name in models if name is not None}
        priced, otherwise = {name: price for name, price in priced.items() if price and has(price)}, none
    names = {}
    for name, price in priced.items():
        if name.isprintable():  # a NUL or half a character would end the query; such a name gets `otherwise`
            names.setdefault(has(price), []).append("'%s'" % name.replace("'", "''"))
    cases = "".join("WHEN model IN (%s) THEN %s " % (",".join(found), column(x) if x else none) for x, found in names.items())
    return "CASE %sELSE %s END" % (cases, otherwise) if cases else otherwise


def tier_sql(models=None):
    """The smallest prompt over the longest step a row passes, 0 under all of them: what price_for takes. For a model
    with two cache prices a call that wrote to the cache is kept apart, as -1 - that: see tier_of."""
    def column(found):
        steps, two = found
        cases = "".join("WHEN %s > %d THEN %d " % (STEP_SQL, step, step + 1) for step in reversed(steps))
        tier = "CASE %sELSE 0 END" % cases if cases else "0"
        return "CASE WHEN cache_write>0 THEN -1-(%s) ELSE %s END" % (tier, tier) if two else tier

    def has(price):
        found = steps_of(price), two_caches(price)
        return found if any(found) else ()

    return by_model(has, column, "0", column((long_steps(), True)), models)


def tier_of(value):
    """(prompt, wrote to the cache) as tier_sql wrote them in one number."""
    return (-1 - value, True) if value < 0 else (value, False)


def since_sql(models=None):
    """The moment before the row from which its price is what it was then: the last day on which the price changed, or for
    one in yuan the last midnight in Beijing if that is later, as the rate is the day's. 0 for a price that never changes."""
    def column(found):
        moments, daily = found
        cases = "".join("WHEN time >= %d THEN %d " % (ms, ms) for ms in reversed(moments))
        changed = "CASE %sELSE 0 END" % cases if cases else "0"
        if not daily:
            return changed
        return "max(%s,%s)" % (changed, BEIJING_DAY_SQL) if cases else BEIJING_DAY_SQL

    def has(price):
        found = tuple(sorted({moment(change["from"]) for change in price.get("changes", [])})), by_the_day(price)
        return found if any(found) else ()

    daily = models is None and any(map(by_the_day, price_names().values()))
    return by_model(has, column, "0", column((change_moments(), daily)), models)


def off_sql(models=None):
    """config.off_peak in SQL, for the prices that have a cheaper time."""
    hours, holidays = peak_times()
    if not hours:
        return "0"
    off = ("NOT ((time/86400000+4)%%7 BETWEEN 1 AND 5 AND (time/3600000)%%24 IN (%s) AND time/86400000 NOT IN (%s))"
           % (",".join(map(str, hours)), ",".join(map(str, holidays))))

    def has(price):
        return any("offpeak" in part for part in (price, *price.get("changes", [])))

    return by_model(has, lambda _: off, "0", off, models)


def group_sql(keys, where, *, hourly=False, detail=False, who=False, priced=True, models=None):
    """Group raw calls or combine their hourly sums using the same pricing dimensions."""
    fields = list(keys)
    if hourly:
        fields.extend(("has_rc", "tier"))
    else:
        fields.extend(("(reported_cost IS NOT NULL) AS has_rc", tier_sql(models) + " AS tier"))
    if priced:  # what a price depends on besides the size of the prompt; the hours keep time and name for this
        fields.extend((since_sql(models) + " AS since", SPEED_SQL + " AS speed", off_sql(models) + " AS off"))
    positions = ", ".join(str(i) for i in range(1, len(fields) + 1))  # what comes after these is added up
    fields.append(HOURLY_TOKENS if hourly else TOKEN_SQL)
    if detail:
        fields.append(HOURLY_DETAIL if hourly else DETAIL_SQL)
        fields.append("MIN(device) AS d0, MAX(device) AS d1, %s AS row_count" % ("SUM(row_count)" if hourly else "COUNT(*)"))
    if who:  # every machine; MIN and MAX above are two of them, and only fill the table of hours
        fields.append("GROUP_CONCAT(DISTINCT device) AS devices")
    table = "hourly AS events" if hourly else "events"
    if not hourly:
        where = "calls>0 AND (%s)" % where  # not the rows taken back, see db.keep_rows
    return "SELECT %s FROM %s WHERE %s GROUP BY %s" % (", ".join(fields), table, where, positions)

def _call_speed(output, duration_ms, ttft_ms=None):
    """Return (tps, decode_tps) for one call; None when timing is unavailable."""
    out = int(output or 0)
    tps = None
    decode_tps = None
    if duration_ms and duration_ms > 0 and out > 0:
        tps = round(out * 1000.0 / duration_ms, 1)
        if ttft_ms and ttft_ms > 0 and (duration_ms - ttft_ms) >= 50 and ttft_ms * 20 < duration_ms * 19:
            decode_tps = round(out * 1000.0 / (duration_ms - ttft_ms), 1)
    return tps, decode_tps

SESSION_RETURN_LIMIT = 1000


def arg(query, name, default="all"):
    return (query.get(name) or [default])[0]


def _parse_iso_date(raw):
    text = (raw or "").strip()
    if not text:
        return None
    if len(text) != 10:
        raise ValueError("date must be YYYY-MM-DD: " + text)
    try:
        day = dt.date.fromisoformat(text)
    except ValueError:
        raise ValueError("invalid date (expected YYYY-MM-DD): " + text)
    if not 1970 <= day.year <= 9998:  # the clocks cannot reckon with the ends of the calendar
        raise ValueError("date out of range: " + text)
    return day


def parse_range(query):
    """Return time window start/end (ms) and bucket unit."""
    value = (query.get("range") or ["7d"])[0]
    now = zone_now()
    # With the hour that is running. A call of a later one, by a clock that is ahead, waits: it has no bar yet either.
    until = zone_ms(now.replace(second=0, microsecond=0)) + (60 - now.minute) * 60_000
    midnight = dt.datetime(now.year, now.month, now.day)
    unit = "day"

    if value == "custom":
        raw_from = (query.get("from") or [""])[0].strip()
        raw_to = (query.get("to") or [""])[0].strip()
        start_d = _parse_iso_date(raw_from)
        end_d = _parse_iso_date(raw_to)
        if start_d is None and end_d is None:
            raise ValueError("custom range requires 'from' date (YYYY-MM-DD)")
        if start_d is None:
            start_d = end_d
        if end_d is None:
            end_d = now.date()
        if start_d > end_d:
            raise ValueError("'from' date must be on or before 'to' date")
        start = dt.datetime(start_d.year, start_d.month, start_d.day)
        end_dt = dt.datetime(end_d.year, end_d.month, end_d.day) + dt.timedelta(days=1)
        start_ms = zone_ms(start)
        end_ms = zone_ms(end_dt)
        unit = "hour" if (end_d - start_d).days < 2 else "day"
        return {"id": "custom", "start": start_ms, "end": end_ms, "from": start_d.isoformat(), "to": end_d.isoformat(), "unit": unit}

    if value == "24h":
        # 24 real hours: by the clock it would be one less or one more when the clock is changed.
        return {"id": value, "start": until - DAY_MS, "end": until, "from": None, "to": None, "unit": "hour"}
    elif value == "today":
        start, unit = midnight, "hour"
    elif value == "30d":
        start = midnight - dt.timedelta(days=29)
    elif value == "all":
        start = None
    else:
        value, start = "7d", midnight - dt.timedelta(days=6)
    return {"id": value, "start": zone_ms(start) if start else 0, "end": until, "from": None, "to": None, "unit": unit}


def build_where(
    start,
    end=None,
    source="all",
    kind="all",
    agent="all",
    model="all",
    fingerprint="all",
    subscription="all",
    session="all",
    session_source="all",
    project="all",
    q="",
    unpriced_models=None,
    device="all",
):
    clauses, params = ["time>=?"], [start]
    if end is not None:
        clauses.append("time<?")
        params.append(end)
    if device != "all":
        clauses.append("device=?")
        params.append(device)
    if source != "all":
        clauses.append("source=?")
        params.append(source)
    if kind == "other":
        clauses.append("kind NOT IN ('turn','session')")
    elif kind != "all":
        clauses.append("kind=?")
        params.append(kind)
    if agent != "all":
        clauses.append("agent=?")
        params.append(agent)
    if model != "all":
        clauses.append("model=?")
        params.append(model)
    if fingerprint != "all":
        clauses.append("fingerprint=?")
        params.append(fingerprint)
    if unpriced_models is not None:
        # Events with an authoritative reported_cost are already priced.
        if not unpriced_models:
            clauses.append("1=0")
        else:
            clauses.append(
                "(reported_cost IS NULL AND model IN (%s))" % ",".join("?" * len(unpriced_models))
            )
            params.extend(unpriced_models)
    if subscription != "all":
        sources = subscription_by_id(subscription).get("sources") or [subscription]
        clauses.append("source IN (%s)" % ",".join("?" * len(sources)))
        params.extend(sources)
    if session != "all":
        clauses.append("session=?")
        params.append(session)
        if session_source and session_source != "all":
            clauses.append("source=?")
            params.append(session_source)
    if project != "all":
        if project == "-":
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM sessions s WHERE s.source=events.source AND s.id=events.session AND s.project<>'')"
            )
        else:
            clauses.append(
                "(source, session) IN (SELECT source, id FROM sessions WHERE project<>'' AND project_key(project)=project_key(?))"
            )
            params.append(project)
    if q and q != "all":
        text = q.strip()
        if text:
            like = "%" + text + "%"
            clauses.append(
                "(model LIKE ? OR raw_model LIKE ? OR fingerprint LIKE ? OR agent LIKE ? OR session LIKE ? OR EXISTS ("
                "SELECT 1 FROM sessions s WHERE s.source=events.source AND s.id=events.session "
                "AND (s.title LIKE ? OR s.project LIKE ?)))"
            )
            params.extend([like, like, like, like, like, like, like])
    return " AND ".join(clauses), params


def filters_of(query):
    return {name: arg(query, name) for name in ("source", "kind", "agent", "model", "fingerprint", "subscription", "session", "session_source", "project", "device")}


def offsets(start, end=None):
    """How many seconds the zone was ahead in that time: more than one number with a summer in it, or when the country
    changed its clocks for good. A look once in 30 days misses no summer."""
    first, last = max(start, FIRST_MS), end or int(time.time() * 1000) + DAY_MS
    return {zone_offset(ms) for ms in (first, *range(first, last, 30 * DAY_MS), last)}


def hours_fit(start):
    """Whether sums by the UTC hour can be put together into the hours and days of the zone: only while its clock is a
    whole number of hours ahead."""
    return zone() is not None and not any(ahead % 3600 for ahead in offsets(start))


def shifted_time_sql(start, end=None):
    """Return (timestamp_expr, sqlite_modifiers): one fast sum while the clock did not change, else row by row."""
    if zone() is None:
        return "time/1000", "'unixepoch','localtime'"
    ahead = offsets(start, end)
    return "tvshift(time)" if len(ahead) > 1 else "time/1000 + %d" % ahead.pop(), "'unixepoch'"


def hour_key(ms):
    """The hour on the zone's clock. The one that comes twice when the clock is set back has a mark the second time."""
    clock = zone_clock_dt(ms)
    return clock.strftime("%Y-%m-%d %H") + (AGAIN if clock.fold else "")


def again_sql(start, end):
    """The mark of `hour_key` for SQL. Hours are only asked for a day or two at a time."""
    last = end or int(time.time() * 1000) + DAY_MS
    twice = [ms for ms in range(start // HALF_HOUR_MS * HALF_HOUR_MS, last, HALF_HOUR_MS) if zone_clock_dt(ms).fold]
    return " || CASE WHEN time>=%d AND time<%d THEN '%s' ELSE '' END" % (twice[0], twice[-1] + HALF_HOUR_MS, AGAIN) if twice else ""


def bucket_sql(unit, start, end=None):
    """SQL expression for a bucket key in the configured timezone."""
    if unit not in ("day", "hour") or zone() is None:
        return BUCKET_SQL[unit] + (again_sql(start, end) if unit == "hour" else "")
    shifted, mods = shifted_time_sql(start, end)
    if unit == "day":
        return "date(%s,%s)" % (shifted, mods)
    return "strftime('%%Y-%%m-%%d %%H', %s,%s)" % (shifted, mods) + again_sql(start, end)


def price_of(row):
    """What a million tokens of one stored row cost."""
    prompt = row["input"] + row["cache_read"] + row["cache_write"]
    whole = row["kind"] == "session" or row["calls"] > 1  # STEP_SQL
    how = (row["time"], speed_of(row["model"], row["raw_model"]), off_peak(row["time"]),
           row["cache_write"] > 0, row["cache_read"] > 0)
    price = price_for(row["model"], 0 if whole else prompt, *how)
    if whole and price and price != price_for(row["model"], prompt, *how):
        price["assumed"] = True  # some of its calls may have been over a step
    return price


class Group:
    """One SQL group (bucket x source x agent x provider x model x has_rc) with cost computed."""

    __slots__ = (
        "bucket",
        "source",
        "agent",
        "provider",
        "model",
        "calls",
        "row_count",
        "input",
        "cache_read",
        "cache_write",
        "output",
        "parts",
        "priced",
        "reported",
        "unpriced",
        "first",
        "last",
        "duration_ms_sum",
        "speed_output",
        "ttft_calls",
        "ttft_ms_sum",
        "decode_ms_sum",
        "decode_output",
        "devices",
    )

    def __init__(self, row):
        self.devices = set(filter(None, row["devices"].split(","))) if "devices" in row.keys() else set()
        self.bucket = row["bucket"]
        self.source = row["source"]
        self.agent = row["agent"]
        self.model = row["model"]
        self.provider = infer_provider(self.model, fallback=row["provider"])
        self.calls = row["n"]
        self.row_count = row["row_count"]
        self.input = row["i"]
        self.cache_read = row["cr"]
        self.cache_write = row["cw"]
        self.output = row["o"]
        self.first = row["t0"]
        self.last = row["t1"]
        self.duration_ms_sum = int(row["dur_ms"] or 0)
        self.speed_output = int(row["dur_out"] or 0)
        self.ttft_calls = int(row["ttft_n"] or 0)
        self.ttft_ms_sum = int(row["ttft_ms"] or 0)
        self.decode_ms_sum = int(row["dec_ms"] or 0)
        self.decode_output = int(row["dec_out"] or 0)
        prompt, wrote = tier_of(row["tier"])
        price = price_for(self.model, prompt, row["since"], row["speed"], row["off"], wrote)
        self.reported = bool(row["has_rc"])
        self.priced = self.reported or (price is not None)
        self.unpriced = 0 if self.priced else self.tokens
        self.parts = cost_of(
            price,
            self.input,
            self.cache_read,
            self.cache_write,
            row["cw1"],
            self.output,
            reported_cost=row["rc"] if self.reported else None,
        )

    @property
    def tokens(self):
        return self.input + self.cache_read + self.cache_write + self.output

    @property
    def cost(self):
        return sum(self.parts)


def times_of(part):
    """What speed and first response are made of. Sums, so that the page can add models up to a company."""
    return [part.decode_output, part.decode_ms_sum, part.ttft_ms_sum, part.ttft_calls, part.speed_output, part.duration_ms_sum]


class Acc:
    """Running totals over groups or raw rows."""

    __slots__ = (
        "calls",
        "input",
        "cache_read",
        "cache_write",
        "output",
        "parts",
        "unpriced",
        "first",
        "last",
        "duration_ms_sum",
        "speed_output",
        "ttft_calls",
        "ttft_ms_sum",
        "decode_ms_sum",
        "decode_output",
    )

    def __init__(self):
        self.calls = self.input = self.cache_read = self.cache_write = self.output = 0
        self.last = self.unpriced = 0
        self.duration_ms_sum = self.speed_output = 0
        self.ttft_calls = self.ttft_ms_sum = self.decode_ms_sum = self.decode_output = 0
        self.first = None
        self.parts = [0.0, 0.0, 0.0, 0.0]

    def add_raw(
        self,
        input_tokens,
        cache_read,
        cache_write,
        output,
        parts,
        ts,
        duration_ms=None,
        ttft_ms=None,
        calls=1,
        unpriced=0,
    ):
        self.calls += calls
        self.input += input_tokens
        self.cache_read += cache_read
        self.cache_write += cache_write
        self.output += output
        self.unpriced += unpriced
        for i in range(4):
            self.parts[i] += parts[i]
        if ts is not None and (self.first is None or ts < self.first):
            self.first = ts
        self.last = max(self.last, ts or 0)
        if duration_ms and duration_ms > 0 and output > 0:
            self.duration_ms_sum += int(duration_ms)
            self.speed_output += int(output)
            if ttft_ms and ttft_ms > 0 and (duration_ms - ttft_ms) >= 50 and ttft_ms * 20 < duration_ms * 19:
                self.decode_ms_sum += int(duration_ms - ttft_ms)
                self.decode_output += int(output)
        if ttft_ms and ttft_ms > 0:
            self.ttft_calls += 1
            self.ttft_ms_sum += int(ttft_ms)

    def add(self, part):
        """A group, or what another Acc holds."""
        self.calls += part.calls
        self.input += part.input
        self.cache_read += part.cache_read
        self.cache_write += part.cache_write
        self.output += part.output
        self.unpriced += part.unpriced
        for i in range(4):
            self.parts[i] += part.parts[i]
        if part.first is not None and (self.first is None or part.first < self.first):
            self.first = part.first
        self.last = max(self.last, part.last or 0)
        self.duration_ms_sum += part.duration_ms_sum
        self.speed_output += part.speed_output
        self.ttft_calls += part.ttft_calls
        self.ttft_ms_sum += part.ttft_ms_sum
        self.decode_ms_sum += part.decode_ms_sum
        self.decode_output += part.decode_output

    @property
    def tokens(self):
        return self.input + self.cache_read + self.cache_write + self.output

    @property
    def cost(self):
        return sum(self.parts)

    @property
    def prompt(self):
        return self.input + self.cache_read + self.cache_write

    @property
    def hit_rate(self):
        return self.cache_read / self.prompt if self.prompt else 0.0

    @property
    def tps(self):
        if self.duration_ms_sum > 0 and self.speed_output > 0:
            return round(self.speed_output * 1000.0 / self.duration_ms_sum, 1)
        return None

    @property
    def decode_tps(self):
        if self.decode_ms_sum > 0 and self.decode_output > 0:
            return round(self.decode_output * 1000.0 / self.decode_ms_sum, 1)
        return None

    @property
    def avg_ttft_ms(self):
        if self.ttft_calls > 0:
            return int(round(self.ttft_ms_sum / self.ttft_calls))
        return None

    def row(self):
        return {
            "tokens": self.tokens,
            "input": self.input,
            "cache_read": self.cache_read,
            "cache_write": self.cache_write,
            "output": self.output,
            "cost": money(self.cost),
            "unpriced": self.unpriced,
            "calls": self.calls,
            "hit_rate": self.hit_rate,
            "tps": self.tps,
            "decode_tps": self.decode_tps,
            "avg_ttft_ms": self.avg_ttft_ms,
            "times": times_of(self),
            "first": self.first or 0,
            "last": self.last,
        }


# The models the calls have, by one seek in the index on (source, model) for each: DISTINCT would read every row.
MODELS_SQL = (
    "WITH RECURSIVE s(source) AS (SELECT MIN(source) FROM events UNION ALL "
    "SELECT (SELECT MIN(source) FROM events WHERE source > s.source) FROM s WHERE source IS NOT NULL), "
    "p(source, model) AS (SELECT source, (SELECT MIN(model) FROM events WHERE source=s.source) FROM s "
    "WHERE source IS NOT NULL UNION ALL "
    "SELECT source, (SELECT MIN(model) FROM events WHERE source=p.source AND model > p.model) FROM p "
    "WHERE model IS NOT NULL) "
    "SELECT DISTINCT model FROM p WHERE model IS NOT NULL"
)
# The same of the hours, by one seek in idx_hourly_model for each. Reading all of them for it was most of the wait for today.
HOURLY_MODELS_SQL = (
    "WITH RECURSIVE m(model) AS (SELECT MIN(model) FROM hourly UNION ALL "
    "SELECT (SELECT MIN(model) FROM hourly WHERE model > m.model) FROM m WHERE model IS NOT NULL) "
    "SELECT model FROM m WHERE model IS NOT NULL"
)


def fetch_groups(conn, start, bucket=None, end=None, hourly=False, **filters):
    where, params = build_where(start, end=end, **filters)
    keys = (bucket_sql(bucket, start, end) + " AS bucket", "source", "agent", "provider", "model")
    opened = not conn.in_transaction
    if opened:  # the names and the rows as of one moment
        conn.execute("BEGIN")
    try:
        sql = group_sql(keys, where, hourly=hourly, detail=True, who=bucket == "session", models=_models_in(conn, hourly))
        return [Group(row) for row in conn.execute(sql, params)]
    finally:
        if opened:
            conn.execute("COMMIT")


def _models_in(conn, hourly):
    return [model for model, in conn.execute(HOURLY_MODELS_SQL if hourly else MODELS_SQL)]


def days_and_machines(conn, start, unit, end=None, hourly=False, **filters):
    """What fetch_groups gives by `unit`, and by machine whichever machine is picked, from one pass over the table:
    going through it is most of the wait for a long time, and it was done for each. The rows are added up by both at once,
    which leaves a few thousand, and those by the one and by the other."""
    picked = filters.pop("device", "all")
    where, params = build_where(start, end=end, **filters)
    keys = (bucket_sql(unit, start, end) + " AS bucket", BUCKET_SQL["device"] + " AS machine", "source", "agent", "provider", "model")
    named = "source, agent, provider, model, has_rc, tier, since, speed, off"
    part = "SELECT %d AS part, %s AS bucket, " + named + ", " + HOURLY_TOKENS + ", " + HOURLY_DETAIL + (
        ", SUM(row_count) AS row_count FROM one%s GROUP BY 1, 2, " + named)
    opened = not conn.in_transaction
    if opened:  # the names and the rows as of one moment
        conn.execute("BEGIN")
    try:
        sql = "WITH one AS (%s) %s UNION ALL %s" % (
            group_sql(keys, where, hourly=hourly, detail=True, models=_models_in(conn, hourly)),
            part % (0, "bucket", "" if picked == "all" else " WHERE machine=?"), part % (1, "machine", ""))
        rows = conn.execute(sql, params if picked == "all" else [*params, picked]).fetchall()
    finally:
        if opened:
            conn.execute("COMMIT")
    return tuple([Group(row) for row in rows if row["part"] == n] for n in (0, 1))


def sessions_used(conn, start, end=None, hourly=False, **filters):
    """Which sessions used which model: (source, session, model), nothing added up."""
    where, params = build_where(start, end=end, **filters)
    sql = "SELECT DISTINCT source, session, model FROM %s WHERE calls>0 AND (%s)"
    if hourly:
        sql = sql.replace("calls>0", "n>0")
    return {tuple(row) for row in conn.execute(sql % ("hourly AS events" if hourly else "events", where), params)}


def money(usd):
    """Exact for a single token, so that whoever adds up bars, days or models gets the same as the total."""
    return round(usd, 10)


def bump(table, key, value):
    table[key] = table.get(key, 0) + value


def blank_bucket(key):
    return {"key": key, "by_model": {}, "cost_by_model": {}, "parts_by_model": {}, "times_by_model": {}}


def _walk(first, last, fmt):
    keys, cursor = [], min(first, last)
    while cursor <= last:
        keys.append(cursor.strftime(fmt))
        cursor += dt.timedelta(days=1)
    return keys


def bucket_keys(unit, start_ms, seen, end_ms=None):
    now = zone_now()
    if unit == "hour":
        # By real hours: one that a clock change leaves out has no bar. In half steps, as Lord Howe moves by 30 minutes.
        last = end_ms - 1 if end_ms is not None else zone_ms(now)
        return list(dict.fromkeys(hour_key(ms) for ms in range(min(start_ms, last), last + 1, HALF_HOUR_MS)))
    anchor = zone_clock_dt(max(start_ms, end_ms - 1)) if end_ms is not None else now
    last = dt.datetime(anchor.year, anchor.month, anchor.day)
    if start_ms:
        first = zone_clock_dt(start_ms)
    elif seen:
        first = dt.datetime.fromisoformat(min(seen))
    else:
        first = last
    first = max(dt.datetime(first.year, first.month, first.day), last - dt.timedelta(days=1500))
    return _walk(first, last, "%Y-%m-%d")


def build_buckets(groups, unit, start_ms, end_ms=None):
    by_key = {}
    for group in groups:
        slot = by_key.setdefault(group.bucket, blank_bucket(group.bucket))
        bump(slot["by_model"], group.model, group.tokens)
        bump(slot["cost_by_model"], group.model, group.cost)
        sums = [("parts_by_model", (group.calls, group.input, group.cache_read, group.cache_write, group.output, group.unpriced))]
        if group.duration_ms_sum or group.ttft_calls:
            sums.append(("times_by_model", times_of(group)))
        for table, values in sums:
            known = slot[table].get(group.model) or [0] * len(values)
            slot[table][group.model] = [a + b for a, b in zip(known, values)]

    out = []
    for key in bucket_keys(unit, start_ms, set(by_key), end_ms=end_ms):
        slot = by_key.get(key) or blank_bucket(key)
        slot["cost_by_model"] = {k: money(v) for k, v in slot["cost_by_model"].items()}
        out.append(slot)
    return out


def build_devices(conn, groups):
    """Usage per machine. `groups` leave the machine filter out, so the others stay visible after picking one."""
    accs, shared = {}, set()
    for group in groups:
        accs.setdefault(group.bucket, Acc()).add(group)
        if group.bucket == "account":
            shared.add(group.agent)
    seen = {row["id"]: row["seen"] for row in conn.execute("SELECT id, seen FROM devices")}
    now = time.time() * 1000
    rows = []
    for dev_id in [d["id"] for d in DEVICES] + sorted(set(accs) - set(DEVICE_BY_ID)):
        info = DEVICE_BY_ID.get(dev_id) or {"label": dev_id or "本机", "label_en": dev_id or "This machine", "stale_hours": None}
        acc = accs.get(dev_id) or Acc()
        last_sync = seen.get(dev_id) or 0
        if not acc.calls and (info["stale_hours"] is None or not seen):
            continue
        limit = info["stale_hours"]
        rows.append(dict(
            acc.row(),
            id=dev_id,
            label=info["label"],
            label_en=info["label_en"],
            last_sync=last_sync,
            state="account" if dev_id == "account" else "never" if not last_sync
            else "stale" if limit and now - last_sync > limit * 3_600_000 else "ok",
            **({"agents": sorted(shared)} if dev_id == "account" else {}),  # whose account it is: several tools have one
        ))
    return rows


def build_names(conn, query, *, hourly=False):
    """The exact names the providers answered with: those of the time asked for with their figures, and all ever seen."""
    info = parse_range(query)
    start = info["start"]
    hourly = hourly and hours_fit(start)
    names = {}
    for group in fetch_groups(conn, start, bucket="name", end=info["end"], hourly=hourly, **filters_of(query)):
        raw, answered = group.bucket.split("\n", 1)
        own = answerer(group.model, answered)
        name, kind = exact_name(own, answered or raw)
        slot = names.setdefault((group.model, name), {
            "acc": Acc(), "kind": kind, "agents": set(), "asked": set(), "efforts": {}, "named": dict(named(own, group.provider), model=group.model)})
        slot["acc"].add(group)
        slot["agents"].add(group.agent)
        slot["efforts"].setdefault(effort_of(group.model, raw), Acc()).add(group)
        slot["asked"] |= asked_instead(own, raw)

    seen = {}
    table = "hourly" if hourly else "events"
    first, last, calls = ("t0", "t1", "n") if hourly else ("time", "time", "calls")
    for row in conn.execute(
        "SELECT model, provider, raw_model, fingerprint, MIN(%s), MAX(%s), SUM(%s) FROM %s WHERE %s>0 GROUP BY 1, 2, 3, 4"
        % (first, last, calls, table, calls)
    ):
        model, provider, raw, answered, first, last, n = row
        own = answerer(model, answered)
        name, kind = exact_name(own, answered or raw)
        slot = seen.setdefault((model, name), dict(named(own, provider), model=model, id=name, kind=kind, first=first, last=last, calls=0, asked=set()))
        slot["asked"] |= asked_instead(own, raw)
        slot.update(first=min(slot["first"], first), last=max(slot["last"], last), calls=slot["calls"] + n)
    return {
        "generated_at": int(time.time() * 1000),
        "since": min((x["first"] for x in seen.values()), default=0),
        "names": sorted((dict(
            slot["acc"].row(),
            id=name,
            kind=slot["kind"],
            agents=sorted(slot["agents"]),
            asked=sorted(slot["asked"]),
            efforts=sorted((dict(acc.row(), effort=word) for word, acc in slot["efforts"].items()), key=lambda x: -x["calls"]),
            **slot["named"],
        ) for (_, name), slot in names.items()), key=lambda x: -x["calls"]),
        "seen": [dict(x, asked=sorted(x["asked"])) for x in sorted(seen.values(), key=lambda x: -x["first"])],
    }


def answerer(model, answered):
    """The model that answered. A call counts for the one its tool names, which may be the one asked for."""
    own, found = known_model(model), known_model(canonical_model(answered))
    return found if own and found and found != own else model


def asked_instead(model, raw):
    """The label of the model asked for, when another one answered. A short name such as "sonnet" is any of them."""
    own, asked = known_model(model), known_model(canonical_model(re.sub(r"\s*[(\[].*", "", raw)))
    return {model_label(asked)} if own and asked and asked != own and re.search(r"\d", raw) else set()


def named(model, provider):
    provider = infer_provider(model, fallback=provider)
    return {"model": model, "label": model_label(model), "provider": provider, "company": get_prices().get("providers", {}).get(provider, provider)}


def found_rows(by_session, by_project, query):
    """The search and the order a page asks for, over all of the rows and before they are cut off: the newest, the dearest
    or the one looked for need not be among the largest. The fields, and capitals, as the page compares them; `loose`, as
    the apps do, also without minding accents or how wide a letter is."""
    loose = arg(query, "loose", "0") == "1"

    def plain(text):
        if not loose:
            return text.lower()
        return "".join(c for c in unicodedata.normalize("NFKD", text) if not "\u0300" <= c <= "\u036f").casefold()

    words = plain(arg(query, "q", "").strip())
    order = arg(query, "sort", "tokens")
    order = order if order in ("last", "cost") else "tokens"
    # What the page says where there is no name is found as it is written there, in the language of the page.
    unnamed, noproject = arg(query, "unnamed", "unknown"), arg(query, "noproject", "")
    project = lambda key, label: noproject or label if key == "-" else label

    def found(rows, texts):
        if words:
            rows = [row for row in rows if words in plain(" ".join(texts(row)))]
        return sorted(rows, key=lambda row: row[order], reverse=True)  # equal ones stay as they are: the larger first

    return (
        found(by_session, lambda x: (x["label"], project(x["project_raw"], x["project"]), x["project_path"], x["agent"],
                                     *(unnamed if model == "unknown" else model for model in x["models"]))),
        found(by_project, lambda x: (project(x["id"], x["label"]), x["project_path"])),
    )


def build_overview(conn, query, *, hourly=False):
    provider_labels = get_prices().get("providers", {})
    info = parse_range(query)
    start, end, unit = info["start"], info["end"], info["unit"]
    filters = filters_of(query)
    hourly = hourly and hours_fit(start)
    groups, machines = days_and_machines(conn, start, unit, end=end, hourly=hourly, **filters)

    totals = Acc()
    models, agents = {}, {}
    for group in groups:
        totals.add(group)
        entry = models.setdefault(
            group.model,
            {"acc": Acc(), "providers": set(), "agents": set(), "provider": group.provider, "priced": False, "reported": False},
        )
        entry["acc"].add(group)
        entry["priced"] = entry["priced"] or group.priced
        entry["reported"] = entry["reported"] or group.reported
        entry["providers"].add(provider_labels.get(group.provider, group.provider))
        entry["agents"].add(group.agent)

        agent_entry = agents.setdefault((group.agent, group.source), {"acc": Acc(), "models": set()})
        agent_entry["acc"].add(group)
        agent_entry["models"].add(model_label(group.model))

    # Sessions and projects. Adding up every session is half of the work, so only the page that lists them asks for it.
    lists = arg(query, "lists") != "0"
    titles, sessions = {}, {}
    if lists:
        titles = {(r["source"], r["id"]): (r["title"], r["project"]) for r in conn.execute("SELECT * FROM sessions")}
        used = set()
        for group in fetch_groups(conn, start, bucket="session", end=end, hourly=hourly, **filters):
            sess_key = (group.source, group.bucket)
            item = sessions.setdefault(sess_key, {"acc": Acc(), "agent": group.agent, "models": set(), "devices": set()})
            item["devices"] |= group.devices
            item["acc"].add(group)
            item["models"].add(group.model)
            used.add((*sess_key, group.model))
    else:
        used = sessions_used(conn, start, end=end, hourly=hourly, **filters)
    model_sessions = {}
    for used_source, used_session, used_model in used:
        model_sessions.setdefault(used_model, set()).add((used_source, used_session))

    by_model = [
        dict(
            item["acc"].row(),
            id=model_id,
            label=model_label(model_id),
            provider=item["provider"],
            providers=sorted(item["providers"]),
            agents=sorted(item["agents"]),
            priced=item["priced"],
            # With a call of no price among them, a price can still be set.
            reported_cost=item["reported"] and not item["acc"].unpriced,
            rates=model_rates(model_id),
            sessions=len(model_sessions.get(model_id, ())),
        )
        for model_id, item in models.items()
    ]
    by_agent = [
        dict(item["acc"].row(), id=name, label=name, source=source, models=sorted(item["models"]))
        for (name, source), item in agents.items()
    ]

    by_session, project_acc = [], {}
    for (source, sess_id), item in sessions.items():
        title, proj = titles.get((source, sess_id), ("", ""))
        first_ts = item["acc"].first or 0
        last_ts = item["acc"].last or 0
        duration_ms = max(0, last_ts - first_ts) if first_ts else 0
        by_session.append(
            dict(
                item["acc"].row(),
                id=sess_id,
                source=source,
                agent=item["agent"],
                label=title or (project_label(proj) if proj else sess_id[:8]),
                project=project_label(proj),
                project_raw=proj or "-",
                project_path=project_path(proj) if proj else "",
                models=sorted(model_label(m) for m in item["models"]),
                devices=sorted(item["devices"]),
                duration_ms=duration_ms,
            )
        )
        slot = project_acc.setdefault(project_key(proj), {"acc": Acc(), "agents": set(), "paths": set()})
        slot["paths"].add(proj)
        slot["acc"].add(item["acc"])
        slot["agents"].add(item["agent"])

    by_project = [
        dict(
            item["acc"].row(),
            id=proj or "-",
            label=project_label(proj),
            project_path=project_path(next(iter(item["paths"]))) if len(item["paths"]) == 1 else "",
            agents=sorted(item["agents"]),
        )
        for proj, item in project_acc.items()
    ]
    for rows in (by_model, by_agent, by_session, by_project):
        rows.sort(key=lambda x: x["tokens"], reverse=True)

    counted = {}  # said only to a page that asks: without these words the answer is the one of before
    if lists and ("q" in query or "sort" in query):
        by_session, by_project = found_rows(by_session, by_project, query)
        counted = {"sessions_matched": len(by_session), "sessions_returned": min(len(by_session), SESSION_RETURN_LIMIT)}

    # Which models there are over the whole time, whatever is picked, and whether all their calls have a price.
    narrowed = any(value != "all" for value in filters.values())
    priced = {}
    for group in fetch_groups(conn, start, end=end, hourly=hourly) if narrowed else groups:
        priced[group.model] = priced.get(group.model, True) and group.priced

    # The name of the picked session, for the page to show while it has no list of them.
    active_filters = []
    session = filters["session"]
    if session != "all":
        found = conn.execute("SELECT title FROM sessions WHERE id=? AND title<>'' ORDER BY source=? DESC LIMIT 1",
                             (session, filters["session_source"])).fetchone()
        active_filters.append({"kind": "session", "id": session, "label": found["title"] if found else session[:8]})

    return {
        "generated_at": int(time.time() * 1000),
        "unit": unit,
        # A tool's own price is one sum: how it divides into the four kinds is worked out, not told.
        "totals": dict(totals.row(), cost_parts=dict(zip(TYPES, (money(v) for v in totals.parts))),
                       cost_parts_estimated=any(group.reported and group.tokens for group in groups)),
        "buckets": build_buckets(groups, unit, start, end_ms=end),
        "by_model": by_model,
        "by_agent": by_agent,
        "by_device": build_devices(conn, machines),
        # Nearly all of the answer's size, and one view of the page needs them.
        **({"by_session": by_session[:SESSION_RETURN_LIMIT], "by_project": by_project,
            "sessions_truncated": len(by_session) > SESSION_RETURN_LIMIT, **counted} if lists else {}),
        "active_filters": active_filters,
        "focus_options": {"models": [{"id": m, "label": model_label(m), "priced": known} for m, known in priced.items()]},
        "timezone": {"id": zone_id()},
    }


_progress = {}  # what was said last, until something is written or an hour begins


def build_progress(conn):
    """How many calls there are by now, and of which tools: asked for again and again while the logs are read the first time.
    Up to the same hour as the pages, which do not count a call by a clock that is ahead either."""
    path, until = conn.execute("PRAGMA database_list").fetchone()[2], parse_range({"range": ["all"]})["end"]
    key = (until, *(written(path + end) for end in ("", "-wal"))) if path else None  # looked at first: what comes meanwhile is counted again
    if key and _progress.get(path, (None,))[0] == key:
        return _progress[path][1]
    tools, most = {}, {}
    # The plus: all of the table is read, and by the index of the times that would take longer.
    for agent, source, provider, calls in conn.execute(
            "SELECT agent, source, provider, sum(calls) FROM events WHERE +time>=0 AND +time<? GROUP BY 1, 2, 3", (until,)):
        if not calls:
            continue
        tool = tools.setdefault((agent, source), {"id": source, "name": agent, "provider": provider, "calls": 0})
        tool["calls"] += calls
        if calls > most.get((agent, source), 0):  # the company whose models it calls most
            most[agent, source], tool["provider"] = calls, provider
    found = sorted(tools.values(), key=lambda x: (-x["calls"], x["name"]))
    said = {"calls": sum(x["calls"] for x in found), "tools": found}
    if key:
        _progress[path] = (key, said)
    return said


def written(path):
    """When a file was last written to, and how long it is."""
    try:
        now = os.stat(path)
    except OSError:
        return None
    return now.st_mtime_ns, now.st_size


GLANCE_DAYS = 182
GLANCE_COMPANIES = ("anthropic", "openai", "google", "xai")  # the page has a colour for each of them
_glance = {}  # what the days before yesterday came to, for an hour unless calls of such a day arrive


def build_glance(conn, *, hourly=False):
    """What a widget shows: each day of the last half year, by company. It is asked for all day long, so it has to be cheap."""
    now = zone_now()
    midnight = dt.datetime(now.year, now.month, now.day)
    start, recent = (zone_ms(midnight - dt.timedelta(days=n)) for n in (GLANCE_DAYS - 1, 1))
    days = {key: {"key": key, "cost": {}, "tokens": {}, "unpriced": 0} for key in bucket_keys("day", start, ())}

    def add(since, end=None):
        for group in fetch_groups(conn, since, bucket="day", end=end, hourly=hourly and hours_fit(since)):
            company = group.provider if group.provider in GLANCE_COMPANIES else "other"
            if group.bucket in days:  # not a call from tomorrow, by a clock that is ahead
                bump(days[group.bucket]["cost"], company, group.cost)
                bump(days[group.bucket]["tokens"], company, group.tokens)
                bump(days[group.bucket], "unpriced", group.unpriced)  # tokens that the cost says nothing of

    path = conn.execute("PRAGMA database_list").fetchone()[2]
    older = meta_get(conn, "older") if hourly else tuple(conn.execute(
        "SELECT COUNT(*), MAX(rowid) FROM events WHERE time>=? AND time<?", (start, recent)).fetchone())
    key = (path, zone_id(), start, get_prices(), older)
    kept = _glance.get(path)
    if kept and kept[0] == key and time.monotonic() < kept[1]:
        days.update(kept[2])
    else:
        add(start, recent)
        if path:  # not one in memory
            yesterday = (midnight - dt.timedelta(days=1)).date().isoformat()
            _glance[path] = (key, time.monotonic() + 3600, {k: day for k, day in days.items() if k < yesterday})
    add(recent, parse_range({"range": ["today"]})["end"])
    return {"generated_at": int(time.time() * 1000), "midnight": zone_ms(midnight + dt.timedelta(days=1)), "days": list(days.values())}


def build_session(conn, query):
    sess_id = (query.get("id") or [""])[0].strip()
    source = (query.get("source") or [""])[0].strip()
    if not sess_id:
        raise ValueError("session id required")

    if not source:
        found = conn.execute(
            "SELECT source FROM events WHERE session=? GROUP BY source ORDER BY SUM(calls) DESC LIMIT 1",
            (sess_id,),
        ).fetchone()
        if found:
            source = found["source"]
        else:
            srow = conn.execute("SELECT source FROM sessions WHERE id=? LIMIT 1", (sess_id,)).fetchone()
            if srow:
                source = srow["source"]
            else:
                raise LookupError("session not found")

    rows = conn.execute(
        "SELECT * FROM events WHERE source=? AND session=? AND calls>0 ORDER BY time ASC, id ASC",
        (source, sess_id),
    ).fetchall()
    smeta = conn.execute(
        "SELECT title, project FROM sessions WHERE source=? AND id=?",
        (source, sess_id),
    ).fetchone()
    if not rows and not smeta:
        raise LookupError("session not found")

    title = smeta["title"] if smeta else ""
    proj = smeta["project"] if smeta else ""
    agent_name = rows[0]["agent"] if rows else next(
        (s["label"] for s in SOURCE_INFO if s["id"] == source), source
    )

    totals = Acc()
    model_accs = {}
    model_reported = {}
    model_switches = []
    fp_accs = {}
    fp_switches = []
    all_turns = []
    cum_tokens = 0
    cum_cost = 0.0
    prev_model = None
    prev_fp = None

    for idx, row in enumerate(rows, start=1):
        m = row["model"]
        raw_m = (row["raw_model"] or m).strip()
        fp = (row["fingerprint"] or raw_m or m).strip()
        is_var = is_variant_fingerprint(m, fp)
        price = price_of(row)
        rc = row["reported_cost"]
        has_rc = rc is not None
        assumed = (not has_rc) and bool(price and price.get("assumed"))
        parts = cost_of(
            price,
            row["input"],
            row["cache_read"],
            row["cache_write"],
            row["cache_write_1h"],
            row["output"],
            reported_cost=rc,
        )
        cost_val = sum(parts)
        prompt = row["input"] + row["cache_read"] + row["cache_write"]
        tok = prompt + row["output"]
        cum_tokens += tok
        cum_cost += cost_val

        dur_ms = row["duration_ms"]
        ttft_ms = row["ttft_ms"]
        call_tps, call_dec_tps = _call_speed(row["output"], dur_ms, ttft_ms)

        unpriced = 0 if has_rc or price else tok
        for acc in (totals, model_accs.setdefault(m, Acc()), fp_accs.setdefault((fp, raw_m, m), Acc())):
            acc.add_raw(row["input"], row["cache_read"], row["cache_write"], row["output"], parts, row["time"],
                        duration_ms=dur_ms, ttft_ms=ttft_ms, calls=row["calls"], unpriced=unpriced)
        model_reported[m] = model_reported.get(m, False) or has_rc
        if prev_model is not None and m != prev_model:
            model_switches.append({"turn": idx, "time": row["time"], "from": prev_model, "to": m})
        prev_model = m
        if prev_fp is not None and fp != prev_fp:
            fp_switches.append({"turn": idx, "time": row["time"], "from": prev_fp, "to": fp})
        prev_fp = fp

        all_turns.append({
            "index": idx,
            "id": row["id"],
            "time": row["time"],
            "model": m,
            "model_label": model_label(m),
            "raw_model": raw_m,
            "fingerprint": fp,
            "is_variant": is_var,
            "provider": infer_provider(m, fallback=row["provider"]),
            "kind": row["kind"],
            "input": row["input"],
            "cache_read": row["cache_read"],
            "cache_write": row["cache_write"],
            "cache_write_1h": row["cache_write_1h"],
            "output": row["output"],
            "calls": row["calls"],
            "context": prompt / row["calls"],
            "tokens": tok,
            "hit_rate": row["cache_read"] / prompt if prompt else 0.0,
            "cost": money(cost_val),
            "cum_tokens": cum_tokens,
            "cum_cost": money(cum_cost),
            "duration_ms": dur_ms,
            "ttft_ms": ttft_ms,
            "tps": call_tps,
            "decode_tps": call_dec_tps,
            "estimated": assumed,
            "priced": has_rc or (price is not None),
            "reported_cost": has_rc,
        })

    models_list = [
        dict(
            acc.row(),
            id=m_id,
            label=model_label(m_id),
            priced=(price_for(m_id) is not None) or model_reported.get(m_id, False),
            reported_cost=model_reported.get(m_id, False),
            rates=model_rates(m_id),
        )
        for m_id, acc in model_accs.items()
    ]
    models_list.sort(key=lambda x: x["tokens"], reverse=True)

    fingerprints_list = [
        dict(
            acc.row(),
            fingerprint=fp,
            raw_model=raw_m,
            model=m_id,
            model_label=model_label(m_id),
            is_variant=is_variant_fingerprint(m_id, fp),
        )
        for (fp, raw_m, m_id), acc in fp_accs.items()
    ]
    fingerprints_list.sort(key=lambda x: (x["is_variant"], x["calls"], x["tokens"]), reverse=True)

    total_turns = len(all_turns)
    truncated = total_turns > 1000
    turns = all_turns[-1000:] if truncated else all_turns

    return {
        "id": sess_id,
        "source": source,
        "agent": agent_name,
        "devices": sorted({row["device"] for row in rows if row["device"]}),
        "label": title or sess_id[:8],
        "project": project_label(proj),
        "project_raw": proj or "-",
        "project_path": project_path(proj) if proj else "",
        "totals": totals.row(),
        "models": models_list,
        "model_switches": model_switches,
        "fingerprints": fingerprints_list,
        "fingerprint_switches": fp_switches,
        "turns": turns,
        "truncated": truncated,
        "total_turns": total_turns,
    }


def _case(branches, otherwise):
    """CASE WHEN ... ELSE ... over (sql, params) pairs: just `otherwise` where no branch differs from it."""
    if all(value == otherwise for _, value in branches):
        return otherwise
    sql, params = "CASE", []
    for (when, when_params), (value, value_params) in branches:
        sql += " WHEN %s THEN %s" % (when, value)
        params += when_params + value_params
    return "%s ELSE %s END" % (sql, otherwise[0]), params + otherwise[1]


def _nested(branches, otherwise):
    """`_case` for conditions of which each holds only where the next one does too, such as longer and longer prompts:
    a branch that gives what would be given without it is left out."""
    kept, later = [], otherwise
    for when, value in reversed(branches):
        if value != later:
            kept.append((when, value))
            later = value
    return _case(kept[::-1], otherwise)


ORDER_TERMS = (("input*?", "input"), ("cache_read*?", "cache_read"), ("(cache_write-cache_write_1h)*?", "cache_write"),
               ("cache_write_1h*?", "cache_write_1h"), ("output*?", "output"))


def cost_order_sql(conn):
    """SQL expression pricing every row in USD * 1e6, honoring authoritative reported_cost."""
    off = off_sql()
    converters = {}

    def by_size(steps, model, at, speed, is_off, currency):
        def rates(prompt, wrote):
            if currency is None:
                price = price_for(model, prompt, at, speed, is_off, wrote)
                return " + ".join(term for term, _ in ORDER_TERMS), [price[k] for _, k in ORDER_TERMS]
            # The rate is that of the row's day, asked for row by row: what is in the currency is divided by it.
            price = price_for(model, prompt, at, speed, is_off, wrote, per=1)
            own = [(term, price[k]) for term, k in ORDER_TERMS if k in price["usd"]]
            theirs = [(term, price[k]) for term, k in ORDER_TERMS if k not in price["usd"]]
            sql = " + ".join(term for term, _ in own)
            if theirs:
                converted = "(%s)/tally_rate_%s(time)" % (" + ".join(term for term, _ in theirs), currency)
                sql = converted + " + " + sql if own else converted
            return sql, [value for _, value in theirs + own]

        def sized(wrote):
            return _nested([(("%s > ?" % STEP_SQL, [step]), rates(step + 1, wrote)) for step in steps], rates(0, wrote))

        return _case([(("cache_write>0", []), sized(True))], sized(False))

    def by_time(steps, model, at, currency):
        def by_peak(speed):
            return _case([((off, []), by_size(steps, model, at, speed, True, currency))],
                         by_size(steps, model, at, speed, False, currency))

        standard = by_peak("")
        marked = [((SPEED_SQL + " = ?", [speed]), value) for speed in ("ultrafast", "fast", "flex")
                  if (value := by_peak(speed)) != standard]
        # nearly every row stops at the first test
        return _case([((UNMARKED_SQL, []), standard), *marked], standard)

    parts, params = [], []
    for (model,) in conn.execute(MODELS_SQL).fetchall():  # no function can be made while a query runs
        price = listed_price(model)
        if price is None:
            continue
        # Its own thresholds and days of change. With those of all models, SQLite had far more to compile than to read.
        steps = steps_of(price)[::-1]
        moments = sorted({moment(change["from"]) for change in price.get("changes", [])}, reverse=True)
        currency = None
        if by_the_day(price):
            currency, = currencies_of(price)  # there is one other currency with a rate by the day, the yuan
            if currency not in converters:
                converters[currency] = rate_of(currency)
                conn.create_function("tally_rate_%s" % currency, 1, lambda ms, at=converters[currency]: at(ms)[0])
        sql, values = _nested([(("time >= ?", [ms]), by_time(steps, model, ms, currency)) for ms in moments],
                              by_time(steps, model, 0, currency))
        parts.append("WHEN ? THEN " + sql)
        params += [model, *values]
    token_case = ("CASE model " + " ".join(parts) + " ELSE 0 END") if parts else "0"
    expr = "CASE WHEN reported_cost IS NOT NULL THEN reported_cost * 1000000.0 ELSE (%s) END" % token_case
    return expr, params


def build_calls(conn, query, *, hourly=False):
    info = parse_range(query)
    start, end = info["start"], info["end"]
    sort = arg(query, "sort", "time")
    raw_dir = arg(query, "dir", "desc").lower()
    direction = "asc" if raw_dir == "asc" else "desc"
    dir_sql = "ASC" if direction == "asc" else "DESC"
    unpriced_flag = arg(query, "unpriced", "0").lower() in ("1", "true", "yes")
    try:
        limit = max(1, min(500, int(arg(query, "limit", "100"))))
        offset = max(0, int(arg(query, "offset", "0")))
    except ValueError:
        limit, offset = 100, 0
    filters = {
        name: arg(query, name)
        for name in ("source", "kind", "agent", "model", "fingerprint", "subscription", "session", "session_source", "project", "device")
    }
    search_q = arg(query, "q", "")

    unpriced_models = None
    if unpriced_flag:
        unpriced_models = [
            r[0]
            for r in conn.execute("SELECT DISTINCT model FROM events WHERE reported_cost IS NULL")
            if price_for(r[0]) is None
        ]

    totals = Acc()
    row_count = 0
    hourly = hourly and hours_fit(start) and not unpriced_flag  # the hours do not know which calls came with a price
    for group in fetch_groups(conn, start, end=end, hourly=hourly, q=search_q, unpriced_models=unpriced_models, **filters):
        totals.add(group)
        row_count += group.row_count

    where, params = build_where(start, end=end, q=search_q, unpriced_models=unpriced_models, **filters)
    where += " AND calls>0"  # not the rows taken back, see db.keep_rows
    if sort == "tokens":
        order, order_params = "(input+cache_read+cache_write+output) %s, time DESC" % dir_sql, []
    elif sort == "context":
        order, order_params = "%s %s, time DESC" % (CONTEXT_SQL, dir_sql), []
    elif sort == "output":
        order, order_params = "output %s, time DESC" % dir_sql, []
    elif sort == "hit_rate":
        order = (
            "(CASE WHEN (input+cache_read+cache_write) > 0 "
            "THEN CAST(cache_read AS REAL) / (input+cache_read+cache_write) "
            "ELSE 0.0 END) %s, time DESC"
        ) % dir_sql
        order_params = []
    elif sort == "tps":
        order = (
            "(CASE WHEN duration_ms IS NOT NULL AND duration_ms > 0 AND output > 0 THEN 1 ELSE 0 END) DESC, "
            "(CASE WHEN duration_ms IS NOT NULL AND duration_ms > 0 AND output > 0 "
            "THEN CAST(output AS REAL) * 1000.0 / duration_ms ELSE 0.0 END) %s, time DESC"
        ) % dir_sql
        order_params = []
    elif sort == "decode_tps":
        order = (
            "(CASE WHEN duration_ms IS NOT NULL AND duration_ms > 0 AND output > 0 THEN 1 ELSE 0 END) DESC, "
            "(CASE WHEN duration_ms IS NOT NULL AND ttft_ms IS NOT NULL AND output > 0 "
            "AND (duration_ms - ttft_ms) >= 50 AND ttft_ms * 20 < duration_ms * 19 "
            "THEN CAST(output AS REAL) * 1000.0 / (duration_ms - ttft_ms) "
            "WHEN duration_ms IS NOT NULL AND duration_ms > 0 AND output > 0 "
            "THEN CAST(output AS REAL) * 1000.0 / duration_ms ELSE 0.0 END) %s, time DESC"
        ) % dir_sql
        order_params = []
    elif sort == "duration":
        order = (
            "(CASE WHEN duration_ms IS NOT NULL AND duration_ms > 0 THEN 1 ELSE 0 END) DESC, "
            "COALESCE(duration_ms, 0) %s, time DESC"
        ) % dir_sql
        order_params = []
    elif sort == "cost":
        expr, order_params = cost_order_sql(conn)
        order = "(%s) %s, time DESC" % (expr, dir_sql)
    else:
        sort, order, order_params = "time", "time %s, id %s" % (dir_sql, dir_sql), []

    # Which rows first, then only those. The table is not in the order of time, so reading every call of a long time
    # from it takes long. With the hub's index idx_events_priced the order by cost or tokens does not look into it.
    found = conn.execute(
        "SELECT rowid FROM events WHERE %s ORDER BY %s LIMIT ? OFFSET ?" % (where, order),
        params + order_params + [limit, offset],
    ).fetchall()
    rows = [row for one in found if (row := conn.execute("SELECT * FROM events WHERE rowid=?", tuple(one)).fetchone())]
    sessions_meta = {}
    for key in {(row["source"], row["session"]) for row in rows}:
        found = conn.execute("SELECT title, project FROM sessions WHERE source=? AND id=?", key).fetchone()
        if found:
            sessions_meta[key] = tuple(found)

    items = []
    for row in rows:
        price = price_of(row)
        rc = row["reported_cost"]
        has_rc = rc is not None
        parts = cost_of(
            price,
            row["input"],
            row["cache_read"],
            row["cache_write"],
            row["cache_write_1h"],
            row["output"],
            reported_cost=rc,
        )
        prompt = row["input"] + row["cache_read"] + row["cache_write"]
        title, proj = sessions_meta.get((row["source"], row["session"]), ("", ""))
        cost_val = sum(parts)
        raw_m = (row["raw_model"] or row["model"]).strip()
        fp = (row["fingerprint"] or raw_m or row["model"]).strip()
        dur_ms = row["duration_ms"]
        ttft_ms = row["ttft_ms"]
        call_tps, call_dec_tps = _call_speed(row["output"], dur_ms, ttft_ms)
        items.append({
            "id": row["id"],
            "time": row["time"],
            "source": row["source"],
            "agent": row["agent"],
            "device": row["device"],
            "provider": infer_provider(row["model"], fallback=row["provider"]),
            "session_id": row["session"],
            "session": title or row["session"][:8],
            "project": project_label(proj) if proj else "",
            "project_raw": proj or "-",
            "model": row["model"],
            "model_label": model_label(row["model"]),
            "raw_model": raw_m,
            "fingerprint": fp,
            "is_variant": is_variant_fingerprint(row["model"], fp),
            "exact": exact_name(row["model"], fp)[0],
            "effort": effort_of(row["model"], raw_m),
            "kind": row["kind"],
            "input": row["input"],
            "cache_read": row["cache_read"],
            "cache_write": row["cache_write"],
            "cache_write_1h": row["cache_write_1h"],
            "output": row["output"],
            "calls": row["calls"],
            "context": prompt / row["calls"],
            "tokens": prompt + row["output"],
            "hit_rate": row["cache_read"] / prompt if prompt else 0.0,
            "cost": money(cost_val),
            "duration_ms": dur_ms,
            "ttft_ms": ttft_ms,
            "tps": call_tps,
            "decode_tps": call_dec_tps,
            "estimated": (not has_rc) and bool(price and price.get("assumed")),
            "priced": has_rc or (price is not None),
            "reported_cost": has_rc,
        })
    return {
        "generated_at": int(time.time() * 1000),
        "range": info["id"],
        "from": info["from"],
        "to": info["to"],
        "sort": sort,
        "dir": direction,
        "total": row_count,
        "offset": offset,
        "limit": limit,
        "totals": totals.row(),
        "rows": items,
    }
