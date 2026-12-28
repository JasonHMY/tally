"""macOS: measure a full read and an incremental read on a disposable Tally backup."""
import resource
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tally import db
from tally.ingest import antigravity


def report(conn):
    print("month (local)    calls  input  cache_read  cache_write  output  total")
    for row in conn.execute("""
        SELECT strftime('%Y-%m',time/1000,'unixepoch','localtime'), sum(calls),
               sum(input),sum(cache_read),sum(cache_write),sum(output),
               sum(input+cache_read+cache_write+output)
        FROM events WHERE source='antigravity' GROUP BY 1 ORDER BY 1"""):
        print(*row)


def check(path):
    db.copy_sqlite_safe(Path.home() / ".local/share/tally/tally.db", path)
    with closing(db.open_db(path)) as conn:
        db.keep_rows(conn)
        print("Before")
        report(conn)
        conn.execute("DELETE FROM meta WHERE k GLOB 'antigravity_file_v*' OR k GLOB 'antigravity_titles_v*'")
        for label in ("Full", "Incremental"):
            start, cpu = time.perf_counter(), time.process_time()
            result = antigravity.ingest(conn)
            conn.commit()
            print(label, result, "wall %.3fs, CPU %.3fs, peak RSS %.1f MiB" % (
                time.perf_counter() - start, time.process_time() - cpu,
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20))
            report(conn)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        check(Path(folder) / "copy.db")
