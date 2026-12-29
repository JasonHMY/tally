# Security

- Logs and databases of the AI tools are only ever read.
- `server.py` listens on `127.0.0.1` and checks `Host`, `Origin` and `Sec-Fetch-Site`.
- `hub.py` listens on a Unix socket behind `tailscale serve`. Every request but `/healthz` must carry exactly one `Tailscale-User-Login`, equal to `TALLY_OWNER_LOGIN`. Settings are only saved from the page's own fixed address, and rows are only taken from a sender that sets a header no other web page can set.
- The published apps send a little anonymous usage data ([what](./docs/privacy.md#usage-data)). `reports/server.py`, which takes it in, only accepts POSTs whose every value is on a fixed list, stores daily counts and no report, writes no access log and keeps no address; `reports/Caddyfile` is what stands in front of it.
- What a machine sends is listed in [docs/protocol.md](./docs/protocol.md): no conversation text, no keys, no logins. A title that looks as if it holds a secret is sent empty.
- On the server, the files written under another user are treated as foreign data: only regular files, limited in size, every value checked, and always filed under that server.
