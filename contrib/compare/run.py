"""Compare local token counts. See README.md for isolated setup and adapter scope."""
import argparse
from contextlib import closing
import importlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CASES = sorted((HERE / "cases").glob("*/expected.json"))
ALL = ("claude", "codex", "gemini", "antigravity")
PAIR = ALL[:2]


def fields(row, keys):
    return sum(row[k] for k in keys.split())


def splitrail(data, tool):
    # Codex output includes reasoning. Gemini and Antigravity report it separately.
    keys = "inputTokens outputTokens cachedTokens"
    if tool in ("gemini", "antigravity"):
        keys += " reasoningTokens"
    return sum(fields(day["stats"], keys) for agent in data["analyzer_stats"]
               for day in agent["daily_stats"].values())


# Commands and JSON readers. Python adapters run in a clean interpreter too.
TRACKERS = {
    "ccusage": (ALL, "ccusage {tool} daily -j -O", lambda d, _: d["totals"]["totalTokens"]),
    "Tokscale": (ALL, "tokscale models --json --offline", lambda d, _: sum(
        fields(r, "input output cacheRead cacheWrite reasoning") for r in d["entries"])),
    "Splitrail": (ALL, "splitrail stats", splitrail),
    "toktrack": (ALL, "toktrack daily --json", lambda d, _: sum(fields(r,
        "total_input_tokens total_output_tokens total_cache_read_tokens "
        "total_cache_creation_tokens total_reasoning_tokens") for r in d)),
    "CodexBar": (PAIR, "codexbar cost --provider {tool} --period all --json",
                 lambda d, _: d[0]["totals"]["totalTokens"]),
    "CodeBurn": (ALL, "codeburn report --from 2026-12-01 --to 2026-12-02 --format json",
                 lambda d, _: fields(d["overview"]["tokens"], "input output cacheRead cacheWrite")),
    "AgentsView": (ALL, "agentsview report usage daily --offline --all --json",
                   lambda d, _: fields(d["totals"], "inputTokens outputTokens cacheReadTokens cacheCreationTokens")),
    "T3 parser": (PAIR + ("antigravity",), "node", lambda d, _: sum(fields(r,
        "uncachedInputTokens cachedInputTokens cacheCreationTokens outputTokens") for r in d)),
}
# (supported tools, Python package or environment variable for source checkout)
READERS = {
    "Tally": (ALL, None),
    "TokenView": (ALL, "TOKENVIEW_SRC"),
    "claude-usage": (PAIR, "CLAUDE_USAGE_SRC"),
    "Monitor": (("claude",), "claude_monitor"),
    "token-tracker": (PAIR, "token_tracker"),
}


def read(name, tool):
    if name in ("Tally", "TokenView"):
        package = name.lower()
        db = importlib.import_module(package + ".db")
        module = "gemini_cli" if tool == "gemini" else tool
        reader = importlib.import_module(package + ".ingest." + module)
        db.init_db("events.db")
        conn = db.open_db("events.db")
        result = reader.ingest(conn)
        if result and result.get("error"):
            raise RuntimeError(result["error"])
        return conn.execute("SELECT coalesce(sum(input+output+cache_read+cache_write),0) FROM events").fetchone()[0]
    if name == "claude-usage":
        import scanner
        scanner.scan(verbose=False)
        return scanner.get_db().execute(
            "SELECT coalesce(sum(input_tokens+output_tokens+cache_read_tokens+cache_creation_tokens),0) FROM turns"
        ).fetchone()[0]
    if name == "Monitor":
        from claude_monitor.data.reader import load_usage_entries
        entries, _ = load_usage_entries()
        return sum(e.input_tokens + e.output_tokens + e.cache_creation_tokens + e.cache_read_tokens for e in entries)
    adapter = importlib.import_module("token_tracker.adapters." + tool)
    return sum(e.total_tokens for e in adapter.load_entries())


def available():
    yield "Tally"
    if sys.platform != "darwin":
        return  # Never launch third-party programs without the network sandbox.
    for name, (_, cmd, _) in TRACKERS.items():
        if name == "T3 parser" and not Path(os.getenv("T3_READER", "")).is_file():
            continue
        if shutil.which(cmd.split()[0]):
            yield name
    for name, (_, dep) in READERS.items():
        if not dep:
            continue
        if dep.isupper():
            if os.getenv(dep) and Path(os.environ[dep]).is_dir():
                yield name
        elif importlib.util.find_spec(dep):
            yield name


def measure(case, name):
    tool = json.loads(case.read_text())["tool"]
    if tool not in (READERS.get(name) or TRACKERS[name])[0]:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        shutil.copytree(case.parent / "home", home, dirs_exist_ok=True)
        for dump in home.rglob("*.db.sql"):  # databases are kept as text
            with closing(sqlite3.connect(dump.with_suffix(""))) as made:
                made.executescript(dump.read_text())
            dump.unlink()
        env = dict(PATH=os.environ["PATH"], HOME=str(home), CFFIXED_USER_HOME=str(home),
                   TMPDIR=str(home), TZ="UTC", TALLY_DATA_DIR=str(home / "data"),
                   AGENTSVIEW_NO_DAEMON="1")
        prefix = ["nice", "-n", "10"]
        if sys.platform == "darwin":
            import pwd

            def quote(path):
                return json.dumps(str(path), ensure_ascii=False)

            account_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
            profile = ('(version 1)(allow default)(deny network*)(deny file-write*)'
                       f'(deny file-read* (subpath {quote(account_home)}))'
                       f'(allow file-read* file-write* (subpath {quote(home)}) (literal "/dev/null"))')
            profile += f'(allow file-read* (literal {quote(Path(__file__).resolve())}))'
            if name == "Tally":
                profile += f'(allow file-read* (subpath {quote(ROOT)}))'
            prefix += ["/usr/bin/sandbox-exec", "-p", profile]
        elif name != "Tally":
            raise RuntimeError("External comparisons require macOS sandbox-exec")

        def invoke(args):
            return subprocess.run(prefix + args, cwd=home, env=env, check=True, timeout=45,
                                  capture_output=True, text=True).stdout

        if name in READERS:
            dep = READERS[name][1]
            src = ROOT if name == "Tally" else ""
            if dep and dep.isupper():
                src = Path(os.environ[dep]).resolve()
            cmd = [sys.executable, "-I", "-B", str(HERE / "run.py"), "--read", name, tool, str(src)]
            return json.loads(invoke(cmd))
        _, command, parse = TRACKERS[name]
        args = command.format(tool=tool).split()
        if name == "AgentsView":
            invoke(["agentsview", "sync"])
        if name == "T3 parser":
            args.append(str(Path(os.environ["T3_READER"]).resolve()))
            if tool == "antigravity":
                args += [tool, str(home / ".gemini/antigravity-cli/conversations")]
            else:
                args += sorted(map(str, home.rglob("*.jsonl")))
        return parse(json.loads(invoke(args)), tool)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tally-only", action="store_true")
    args = parser.parse_args()
    names = ["Tally"] if args.tally_only else list(available())
    print("| Case | Expected | " + " | ".join(names) + " |")
    print("|---|" + "---:|" * (len(names) + 1))
    for case in CASES:
        expected = json.loads(case.read_text())["tokens"]
        cells = [case.parent.name, str(expected)]
        for name in names:
            try:
                actual = measure(case, name)
                cells.append("—" if actual is None else "right" if actual == expected else str(actual))
            except (subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError, OSError) as exc:
                if name == "Tally":
                    raise
                print(case.parent.name, name, getattr(exc, "stderr", None) or str(exc), file=sys.stderr)
                cells.append("no result")
        print("| " + " | ".join(cells) + " |", flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--read"]:
        if Path.cwd() != Path.home() or os.getenv("TALLY_DATA_DIR") != str(Path.cwd() / "data"):
            raise SystemExit("Use the comparison runner to create a disposable home.")
        _, _, name, tool, src = sys.argv
        if src:
            sys.path.insert(0, src)
        print(read(name, tool))
    else:
        main()
