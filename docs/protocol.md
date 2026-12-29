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

One session record is `[source, id, title, project]`: strings, at most 40, 200, 80, 500. An empty title or project never replaces one the hub has; one space takes the hub's away, either or both. A collector that sends no `X-Tally-Sent` is 2.4.2 or older: its titles of Kimi, Gemini CLI, Qwen Code, OpenCode and Copilot CLI and its folders of Cline, Roo Code and Kilo Code are not taken.

## Machine to hub

`POST /api/push`, `Content-Type: application/json`, `Content-Encoding: gzip`, `X-Tally-Push: 1`. Body:

```json
{"v": 1, "device": "laptop", "events": [[…18…]], "sessions": [[…4…]]}
```

- At most 5 000 events and 5 000 sessions per request, 4 MB compressed, 32 MB unpacked.
- `device` is one of the machines in `hub.json`. The hub's own id and `account` are refused.
- The hub checks the whole request before writing, writes it in one transaction, and answers `200 {"ok": true, "events": n, "sessions": m}`. Any bad record: `400`, nothing written.
- Where somebody has picked in the settings how often the numbers are to be new, that answer also has `"refresh": seconds` (30 to 3600). A sender may follow it. Without it, it sends as often as it was set up to. The collector run as a job (`--when-due`) follows it, and is back at ten minutes after an answer without it ([hub.md](./hub.md#how-often)).
- What is wrong with the request as a whole, whatever its records are, is `409 {"error": "Conflict", "reason": …}` without `after`, nothing written: `"version"`, a `v` the hub does not speak, or `"device"`, a machine that `hub.json` does not name. The sender stops for this run, keeps everything due and says which it was.
- An older hub, one that knows no `reason`, says `400` to these too. So before a sender sets a record aside as a bad one (`400`, `413` or `422` for a request of that record alone), it sends a request with both lists empty. If that is not taken either, nothing is set aside and the run ends. If it is, the record is sent once more by itself, with the next number, since the hub may have been put right in between. Only a second refusal sets it aside.
- What an older sender has set aside is due once more after its update, once.
- The sender clears its `dirty` marks only after that 200. Lost answer = same batch sent again = same ids = nothing counted twice.
- A request with both lists empty is a heartbeat: it only moves the machine's last-seen time. A sender with nothing new sends one when the hub has not answered it for ten minutes, not each time it runs; and it sends `limits` again only when they say something new, so that the hub can keep what it has added up.
- `X-Tally-Sent: n` numbers the requests of a machine, each greater than the last one the hub took. The answer then also has `after` (the number taken before this one), `copies` (a name for what the hub keeps of this machine) and `now` (the hub's clock, epoch ms).
  - The last number again with the same content: `200`, it was done already. Any other number that is not greater: `409 {"error": "Conflict", "after": last}`, nothing written, and the sender goes on from `last`.
  - `copies` has a new name (also after a gap in the numbers, which a hub sees whose backup was put back), or `after` is less than the sender's own last number (a backup was put back): the sender sends everything it has once more, after what is new, for at most three minutes in each run.
  - Without the header, from a collector before the numbers: accepted as ever. Once the machine has used numbers, only ids that the hub does not know are added.
- A record more than a day ahead of the hub's clock is refused like a bad one. The `400` carries `now`; the sender keeps the record until its time has come.

### What is left of each plan

A body may have one more key, `limits`: what the tools on this machine know about their plans, at most 40 of

```json
{"provider": "anthropic", "name": "Claude", "plan": "Max", "at": 1798436765253,
 "windows": [{"scope": "", "minutes": 10080, "used": 57.0, "resets": 1798603200000}]}
```

- `provider` 1–40 characters, `name` 1–40, `plan` 0–40 (empty: not known). `at`: when the tool learned it, epoch ms.
- 1 to 12 windows. `scope` 0–40: the models a window is only for, empty for the whole plan. `minutes` 1 … 527 040, `used` 0 … 100 percent, `resets` epoch ms, or null when it has not started. A window may have an `at` of its own, when it was read longer ago than the newest one.
- Two more keys may be there. `seat`, 1 … 99: which of several accounts it is in T3 Code's own order, so that they are shown in that one. `before`, at most 8 pairs of epoch ms: when a week of this account would have ended that was broken off since, because the provider started the next one early, and an hour after that one began. What another machine read of such a week is out of date and is not shown. Read later than the second time, it is another account's. A hub before 2.5.2 refuses a list with any of these keys: update the hub first.
- The list replaces what this machine sent before. It is sent by itself, after the usage, so that a hub from before this key refuses nothing else.
- Nothing in it names an account. The hub takes two for the same one when their longest window starts again at the same time, to ten minutes, or did before it was broken off, and keeps the newest number of each window.

## Files on the server itself

`collect.py --out` runs there as another user, without network, and writes `out/YYYY-MM.jsonl.gz` (UTC month of `time`): one usage record per line, the whole month each time, through a temporary file and a rename, and only when a record of that month changed. After every successful run it rewrites `out/heartbeat` (any content; the hub reads only its mtime). No session records, `session` stays, no titles, no paths.

The hub treats those files as foreign input: regular files only, never through a symlink, at most 64 MB packed and 1 GB unpacked, at most 4 KB per line, every record checked as above, and the machine is always the hub's own whatever the file says. A bad line is skipped and counted, the rest is used. A file is read again only when its mtime or size changed.

## At the hub

- Rows are only added or updated, never deleted. When several machines sent the same id, one of them counts: the fullest of what each said last (input, cache read, cache write and output together), of equals the one that counted before, and only if none of them did, the one with the earliest `time`. So a call stays with its machine when another one sends a corrected time first; the time shown is the one of the owner's own latest copy. A machine changes only its own copy. A row whose numbers are all zero was taken back by its sender (it is counted under finer ids now) and counts as no call.
- Rows of `cursor` and `grokbot` (`tally.config.ACCOUNT_SOURCES`) that a machine sends are shown under the device `account`: each machine sees the same whole account, and its fullest copy of a call counts as for all others. Rows from the server's own files stay the server's.
- `devices.seen` = time of the last accepted push, or the mtime of `out/heartbeat` for the hub itself.

## A machine that may not send: its records are fetched

The hub lets in the owner's own login only. A machine without it, such as a tagged one, counts for itself and sends nothing. Another machine, which may send, fetches what it has counted over SSH and pushes it under its name. Nothing changes at the hub: these are ordinary requests with that `device`.

The sender opens one connection, tried once, and runs on the other machine:

```
ssh -T -o BatchMode=yes [-F FILE] HOST nice -n 10 python3 -I -B .local/share/tally/current/collect.py --hand-over=CURSOR
```

which reads the logs there once and writes to its standard output, gzip-packed, one JSON value per line, the last one `["end"]`. Nothing else goes to standard output; what is logged goes to standard error.

```
{"v": 1, "schema": 10, "cursor": "0f3a9c…", "failed": []}
["e", …18 values of a usage record…]
["s", source, id, title, project, state]
["end"]
```

- All rows are from one moment of the database there (one SQLite read transaction); its files are never copied.
- `CURSOR` is the `cursor` of the last answer the sender has stored, or empty: 32 hex digits, made anew for every answer. The database there keeps the last few of them, each with how far it had noted changes, and always the one it was last asked with, so lost answers do not use them up. The answer holds the records that were added or changed since. With an empty or unknown one it holds all of them, as after the database there was built anew or a backup of it was put back: what was made after the backup is not in it.
- `state` is `1`, or `4`, `5` or `6` when the title, the project or both of the session were taken back.
- `schema` is that of the database. Both machines run the same release: another number is refused.
- `failed` names the tools that could not be read there.
- Exit status `0` only when the whole answer was written. `3`: a run is still going on there.
- An answer is stored whole or not at all: exit status `0`, the packing intact and the last line there.
- It is also not taken, and the connection ended, past 256 MB packed, 2 GB unpacked or 5 000 000 lines. A first answer of 300 000 calls is about 11 MB packed.
- The whole of it may take 120 seconds. The count runs there in a process and session of its own and is finished when the connection is gone, so a count that takes longer, as the first one does, is fetched by a later run. The folders of `hub.json` are not used there: they are those of the Macs.

The sender keeps the answers in a database of their own, `relay/<device>/tally.db` in its data folder, apart from what it has read itself. It is a cache like any other: built anew, everything is fetched again. Only a row that differs from what is there becomes due (a session with a name taken back also when it does not), a row that the other machine no longer has stays as it is, a name that waits to be taken back waits until the hub has answered or the name is there again, and the cursor is stored in the same transaction as the rows. From that database it pushes as any collector does, with its own `X-Tally-Sent` numbers, and without `limits`: those would be its own. When the hub answers a request with `409` and `after`, it has taken more than this database knows of, as after a backup of it was put back, or an answer was lost, which looks the same: then everything in it is sent once more. When the fetch fails, it sends nothing at all, so the hub does not take the other machine for alive. A machine that does not answer is no fault (`waiting=` in the log, exit status `0`): it is asked again in the next run.
