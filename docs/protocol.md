# How usage travels between machines

Sender and receiver are written against this page; change it first, then both sides.

## One usage record

A JSON array of exactly 18 values, in the order of `tally.db.EVENT_COLUMNS`:

| # | field | type | rule |
|---|---|---|---|
| 0 | id | str, 1–300 | stable for the same call on every machine and every rescan. The only key: same id = same call, never counted twice |
| 1 | source | str, 1–40, `[a-z0-9_]` | tool id, e.g. `claude`, `codex`, `antigravity`, `grok` |
| 2 | session | str, 0–200 | |
| 3 | agent | str, 1–60 | tool name as shown |
| 4 | provider | str, 1–40 | |
| 5 | model | str, 1–120 | canonical model id |
| 6 | raw_model | str, 0–200 | the model asked for, as in `claude-opus-5-6 (high) [fast]` |
| 7 | fingerprint | str, 0–200 | the name the provider answered with |
| 8 | kind | str, 1–20 | `turn`, `compaction`, … or `day` for a whole-day total |
| 9 | time | int | epoch ms, from 2023-01-01 to one day ahead of now |
| 10–14 | input, cache_read, cache_write, cache_write_1h, output | int | 0 … 10^12. `input` excludes both cache parts; `cache_write_1h` ≤ `cache_write` |
| 15 | reported_cost | number or null | USD, 0 … 10^6, finite |
| 16–17 | duration_ms, ttft_ms | int or null | 1 … 86 400 000 |

No `bool` where a number is asked for. No text of any conversation, no account names, no credentials, ever.

One session record is `[source, id, title, project]`: strings, at most 40, 200, 80, 500.

## Machine to hub

`POST /api/push`, `Content-Type: application/json`, `Content-Encoding: gzip`, `X-Tally-Push: 1`. Body:

```json
{"v": 1, "device": "laptop", "events": [[…18…]], "sessions": [[…4…]]}
```

- At most 5 000 events and 5 000 sessions per request, 4 MB compressed, 32 MB unpacked.
- `device` is one of the machines in `hub.json`. The hub's own id and `account` are refused.
- The hub checks the whole request before writing, writes it in one transaction, and answers `200 {"ok": true, "events": n, "sessions": m}`. Any bad record: `400`, nothing written.
- The sender clears its `dirty` marks only after that 200. Lost answer = same batch sent again = same ids = nothing counted twice.
- A request with both lists empty is a heartbeat: it only moves the machine's last-seen time.

### What is left of each plan

A body may have one more key, `limits`: what the tools on this machine know about their plans, at most 40 of

```json
{"provider": "anthropic", "name": "Claude", "plan": "Max", "at": 1798436765253,
 "windows": [{"scope": "", "minutes": 10080, "used": 57.0, "resets": 1798603200000}]}
```

- `provider` 1–40 characters, `name` 1–40, `plan` 0–40 (empty: not known). `at`: when the tool learned it, epoch ms.
- 1 to 12 windows. `scope` 0–40: the models a window is only for, empty for the whole plan. `minutes` 1 … 527 040, `used` 0 … 100 percent, `resets` epoch ms, or null when it has not started.
- The list replaces what this machine sent before. It is sent by itself, after the usage, so that a hub from before this key refuses nothing else.
- Nothing in it names an account. The hub takes two for the same one when their longest window starts again at the same time, to ten minutes, and keeps the newest number of each window.

## Files on the server itself

`collect.py --out` runs there as another user, without network, and writes `out/YYYY-MM.jsonl.gz` (UTC month of `time`): one usage record per line, the whole month each time, through a temporary file and a rename, and only when a record of that month changed. After every successful run it rewrites `out/heartbeat` (any content; the hub reads only its mtime). No session records, `session` stays, no titles, no paths.

The hub treats those files as foreign input: regular files only, never through a symlink, at most 64 MB packed and 1 GB unpacked, at most 4 KB per line, every record checked as above, and the machine is always the hub's own whatever the file says. A bad line is skipped and counted, the rest is used. A file is read again only when its mtime or size changed.

## At the hub

- Rows are only added or updated, never deleted. An id that exists belongs to the machine that sent it first: only that machine can change its values, the same id from another one is ignored. A row whose numbers are all zero was taken back by its sender (it is counted under finer ids now) and counts as no call.
- Rows of `cursor` and `grokbot` (`tally.config.ACCOUNT_SOURCES`) that a machine sends get the device `account`: each machine sees the same whole account. Rows from the server's own files stay the server's.
- `devices.seen` = time of the last accepted push, or the mtime of `out/heartbeat` for the hub itself.
