#!/usr/bin/env python3
"""Adds the days since the last one to the rates of the yuan in prices.json. Run it by hand, before a release:

    python3 contrib/update_rates.py

It reads one public table of the State Administration of Foreign Exchange (the central parity rates that the People's
Bank of China has announced every working day), sends nothing but two dates, checks what comes back, and leaves the file
as it was if anything is off. Tally itself never goes there."""

import datetime as dt
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

PRICES = Path(__file__).resolve().parents[1] / "prices.json"
PAGE = "https://www.safe.gov.cn/AppStructured/hlw/RMBQuery.do?startDate=%s&endDate=%s"
FIRST = dt.date(2024, 12, 31)
DOLLAR = "美元"
MOST_A_DAY = 0.015  # the rate has never moved as much in one day, so a number that does is read wrong
LONGEST_HOLIDAY = 15  # days without an announcement


def parse(page):
    """{day: yuan for a dollar} of the table on the page, which gives them for 100 dollars."""
    table = re.search(r'id="InfoTable".*?</table>', page, re.S)
    rows = [[re.sub(r"<!--.*?-->|<[^>]+>|&nbsp;|\s", "", cell) for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
            for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table[0] if table else "", re.S)]
    if not rows or rows[0][:1] != ["日期"] or DOLLAR not in rows[0]:
        raise ValueError("no table of rates with a column for the US dollar on the page")
    column, found = rows[0].index(DOLLAR), {}
    for row in rows[1:]:
        if len(row) > column and re.fullmatch(r"\d{4}-\d\d-\d\d", row[0]):
            hundred = float(row[column])
            if not 500 < hundred < 900:
                raise ValueError("%s: %s is not the price of 100 dollars in yuan" % (row[0], row[column]))
            found[row[0]] = round(hundred / 100, 4)
    return found


def known(fx):
    return {"%s-%s" % (month, day): rate for month, days in fx.get("days", {}).items() for day, rate in days.items()}


def merge(old, new, today):
    """The old days with the new ones, which have to fit to them."""
    if old and max(old) not in new:
        raise ValueError("the page no longer lists %s" % max(old))
    for day, rate in new.items():
        if old.get(day, rate) != rate:
            raise ValueError("%s was %s and is now %s" % (day, old[day], rate))
        if dt.date.fromisoformat(day) > today:
            raise ValueError("%s is not yet" % day)
    days = sorted({**old, **new}.items())
    for (before, a), (day, b) in zip(days, days[1:]):
        if day in old:
            continue
        if abs(b / a - 1) > MOST_A_DAY:
            raise ValueError("%s: from %s to %s in one step" % (day, a, b))
        if (dt.date.fromisoformat(day) - dt.date.fromisoformat(before)).days > LONGEST_HOLIDAY:
            raise ValueError("no rate between %s and %s" % (before, day))
    return dict(days)


def written(text, days, today):
    """The file with these days, a month to a line, and everything else as it was."""
    months = {}
    for day, rate in days.items():
        months.setdefault(day[:7], []).append('"%s": %s' % (day[8:], rate))
    lines = ",\n".join('        "%s": {%s}' % (month, ", ".join(found)) for month, found in months.items())
    text, blocks = re.subn(r'"days": \{(?:\}|.*?\n      \})', lambda _: '"days": {\n%s\n      }' % lines, text, count=1, flags=re.S)
    text, reads = re.subn(r'("CNY": \{[^{}]*?"read": ")[^"]*', lambda m: m[1] + today.isoformat(), text, count=1)
    if (blocks, reads) != (1, 1) or known(json.loads(text)["fx"]["CNY"]) != days:
        raise ValueError("the file is not laid out as expected")
    return text


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=60) as answer:
        return answer.read().decode("utf-8")


def update(path=PRICES, get=fetch, today=None):
    """The days that were added."""
    today = today or (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).date()  # the day it is in Beijing
    text = path.read_text(encoding="utf-8")
    old = known(json.loads(text)["fx"]["CNY"])
    start, new = max(map(dt.date.fromisoformat, old), default=FIRST), {}  # the last one again: it must agree
    while start <= today:
        end = min(today, start + dt.timedelta(days=365))  # the page takes a year at most
        new.update(parse(get(PAGE % (start, end))))
        start = end + dt.timedelta(days=1)
    days = merge(old, new, today)
    added = sorted(set(days) - set(old))
    if added:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(written(text, days, today), encoding="utf-8")
        os.replace(tmp, path)
    return added


if __name__ == "__main__":
    try:
        found = update()
    except (OSError, ValueError) as error:
        sys.exit("Nothing was changed: %s" % error)
    print("%d new day(s)%s" % (len(found), ": %s … %s" % (found[0], found[-1]) if found else ""))
