# Contributing to Tally

Thank you for helping improve Tally!

## Design Principles

- **Zero third-party dependencies**: keep the backend on Python 3 standard library (`>= 3.10`) and the frontend on vanilla ES Modules (no external CDNs or build tools).
- **Read-only on upstream agent logs**: never modify another agent's database or log files. For live SQLite databases in WAL mode, use `tally.db.copy_sqlite_safe()` to snapshot before reading.
- **Privacy & localhost safety**: never log or upload user session content, and keep `127.0.0.1` binding plus `Host` / `Origin` checks intact.

## Running Tests

```bash
./run-tests.sh                                          # every file at the same time
python3 -m unittest discover -s tests -t . -v           # one after the other
TALLY_RECONCILE=1 python3 -m unittest tests.test_http_and_reconcile -v   # also read your own logs, into a temporary database
```

`sh mac/build.sh && sh mac/check.sh` builds the Mac app and starts it once with an empty home folder.

`python3 server.py --demo --port 8798` shows the page with made-up data. While it runs, `node contrib/pictures.mjs` takes the pictures of the README from it; the panel of the Mac app comes from a folder (see the head of that file).

## Updating Model Prices

Edit `prices.json` with USD rates per 1M tokens (`input`, `output`, `cache_read`, `cache_write`, and optional `cache_write_1h`). Set `"assumed": true` only if official published pricing is not yet available.

For personal overrides without dirtying git, edit prices in the UI (saved to `data/prices.local.json`).

## Adding a Tool

1. Create `tally/ingest/<agent>.py` exporting `SOURCE_META` and `ingest(conn, ...)`.
2. Split tokens into the four mutually exclusive buckets: `input`, `cache_read`, `cache_write`, `output` (plus `cache_write_1h` when known, `reported_cost` if authoritative, and optional `raw_model` / `fingerprint` / `duration_ms` / `ttft_ms`).
3. Use `tally.db.make_event()`, `insert_events()`, and `upsert_sessions()`, and assign stable deduplicated event IDs.
4. Register the module in `tally/ingest/__init__.py` (`INGESTORS` and `SOURCE_INFO`), and `subscriptions.json`.
5. Add synthetic fixture tests in `tests/test_ingestors.py` using neutral placeholder paths (no personal usernames, real session UUIDs, or machine-specific paths).
6. Document the new source in `README.md`.

## Languages

A correction is a line in `web/js/lang/<id>.js` (the page and the apps; run `node contrib/words.mjs` afterwards) or `shared/words/<id>.lproj/Localizable.strings` (what only the apps and the widgets say). A new language:

1. Copy `web/js/lang/en.js` to `web/js/lang/<id>.js` and translate it. Keep the keys, their order and what is in `{braces}`; keep the words short, the panel is 440 points wide.
2. Add it to `LANGS` in `web/js/i18n.js`, with its own name and its locale. Numbers and dates follow from the locale. Then run `node contrib/words.mjs`.
3. For the apps, copy a folder in `shared/words`, translate it, and add the language to `CFBundleLocalizations` in `mac/Info.plist` and `ios/project.yml`.
4. Run the tests: they find missing keys and placeholders. Then look at every view of the page in the new language, in a narrow window too.

## License

By submitting a contribution, you agree that your work will be licensed under the [Apache License 2.0](./LICENSE).
