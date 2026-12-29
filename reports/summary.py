#!/usr/bin/env python3
"""What the reports add up to, on the machine that has them.   python3 summary.py [--db FILE] [--days 30]"""

import argparse
import contextlib
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--db", default="/var/lib/tally-reports/reports.db")
    parser.add_argument("--days", type=int, help="today and the days before it, so many in all")
    args = parser.parse_args()
    today = datetime.now(timezone.utc).date()
    since, until = ((today - timedelta(days=args.days - 1)).isoformat(), today.isoformat()) if args.days else ("", "9")
    total = Counter()
    with contextlib.closing(sqlite3.connect(Path(args.db).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        for event, device, version, field, value, n in conn.execute("SELECT event, device, version, field, value, n FROM counts WHERE day BETWEEN ? AND ?", (since, until)):
            total[event, field, value] += n
            if not field:  # the reports themselves: from what kind of device, and which version of the app
                total[event, "device", device] += n
                total[event, "version", version] += n
    for (event, field, value), n in sorted(total.items()):
        print("%-8s %-15s %-32s %d" % (event, field or "(reports)", value or "-", n))


if __name__ == "__main__":
    main()
