# The receiving end of the usage data

What the apps we publish send ([privacy policy](../docs/privacy.md#usage-data)) arrives here. There is one address, `POST /report`, and nothing that can be read from outside. It shares no code, data or process with the hub (`hub.py`).

- A report is taken as a whole or not at all: a field or value that is not on the list (`report-list.json`; models are those of `prices.json`), more than 4096 bytes, or a key that comes twice, and it is refused.
- Limits: 120 reports a minute and 20,000 a day, from everywhere together. The day's number is kept in the database, so a restart does not reset it. A request has 4 seconds from its first byte to its last, however slowly it is fed. The app gives up after 5 silent seconds and sends again the next day, so what cannot be written within 4 seconds, because something else holds the database, is not counted: otherwise it would count twice.
- A version of the app that is not among the `versions` of `report-list.json` is counted as `other`, so made-up versions add no rows. The database holds at most 200 MB; before it is full the oldest days go. Only when a single day does not fit is the answer 429, and `journalctl -u tally-reports` says `full`.
- **No single report is kept.** Each is added to counts by date, event, kind of device, version of the app, field and value as it arrives. The database holds that table, and one line that says how many reports came today.
- No access log is written; addresses and headers are not kept.

## Setting it up

1. Copy `server.py`, `summary.py` and `report-list.json`, and `prices.json` from the top of the repository, to `/opt/tally-reports/`. They belong to root; everybody else may only read them.
2. Put `tally-reports.service` into `/etc/systemd/system/`, then `systemctl daemon-reload && systemctl enable --now tally-reports`. It runs as a temporary user without rights, may write only to `/var/lib/tally-reports`, and listens only on `127.0.0.1:8790`. `tests/test_reports.py` starts this unit where systemd is at hand; look at `systemctl status` and `journalctl -u tally-reports` all the same.
3. Add a subdomain (behind Cloudflare), and put what is in [`Caddyfile`](./Caddyfile) into the server's own, with your domain. It lets only `POST /report` through and answers 404 to everything else, passes on only `Content-Type` and `Content-Length` (Caddy writes the `Host` of the connection itself), and logs nothing when something fails. **Do not add `log` to this site.**
4. Three things to try. After each, look at `journalctl -u caddy` and `journalctl -u tally-reports`: **no address of a sender may appear** (search for your own public address, `remote_ip`, `client_ip` and `Cf-Connecting-Ip`).
   - A good report: the answer is 204, and `summary.py` shows one more.
   - An error by the proxy: a request of more than 4096 bytes (`head -c 5000 /dev/zero | curl -i --data-binary @- https://reports.example.org/report`) is answered with 413. To see what a broken receiving end looks like: 502 when its answer is no HTTP at all; when it breaks off in the middle, the proxy passes on the status it had already named, such as 200, and that is **no error**. When a sender breaks off in the middle of its request, the proxy notes 499 and passes nothing on.
   - The service stopped: after `systemctl stop tally-reports` a report is answered with 502. Start it again.

   What else is set for the whole server (`debug`, an access log for every site, `trusted_proxies`) cannot be tried here; what the logs say in these three cases decides.
5. Name the address when the app is packaged: `TALLY_REPORT=https://reports.example.org/report sh mac/build.sh …`; for the iPhone, `TALLY_REPORT=…` goes to `xcodebuild`. In the repository it is empty, and **without it nothing is sent**.

## Reading the counts

```sh
cd /opt/tally-reports && sudo python3 summary.py --days 30   # today and the 29 days before
```

Each line is an event, a field, a value and a count. The line `(reports)` is how many reports of that event came; `device` and `version` split them by kind of device and version of the app.

## Changing the list

The apps and the receiving end use the same `report-list.json` and `prices.json`. **Bring both to the server before a new version of the app goes out.** Otherwise a report with a new value, such as a new model, is refused as a whole and not sent again, and a new version of the app is counted as `other`. A test fails when the version in `tally/config.py` is missing from `versions`. The list only grows: older apps go on sending the older values.

## Taking it away

`systemctl disable --now tally-reports`, and take the site out of the Caddyfile. The apps then drop what they cannot send or keep it for the next day; nothing else about them changes.
