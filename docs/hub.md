# Several machines, one page

Three parts: a **hub** on a server that is always on, a **collector** on every machine, and [Tailscale](https://tailscale.com) between them, which also tells the hub who is asking. The server needs Linux with systemd and Python 3.10 or newer. All machines must be signed in to the same Tailscale network with your own login (not as tagged devices), and [HTTPS](https://tailscale.com/kb/1153/enabling-https) must be switched on for it.

## 1. Name the machines

On the server:

```sh
sudo git clone https://github.com/JasonHMY/tally /opt/tally
cd /opt/tally
sudo nano hub.json
```

```json
{
  "origin": "https://server.your-net.ts.net:8452",
  "timezone": "Europe/Berlin",
  "devices": [
    { "id": "laptop", "label": "Laptop" },
    { "id": "desktop", "label": "Desktop", "stale_hours": 6 },
    { "id": "server", "label": "Server" }
  ],
  "own": "server"
}
```

| Key | What it is |
| --- | --- |
| `origin` | the address the page will have: the server's name in Tailscale and a free port |
| `timezone` | where a day begins |
| `devices` | your machines; `id` is made of `a-z`, `0-9` and `-`, and never changes later |
| `stale_hours` | how long a machine may be silent before the page says so (24) |
| `own` | the machine the hub runs on |
| `lang` | `en`, `zh`, `zh-Hant`, `ja`, `ko`, `es`, `fr`, `de`, `pt-BR` or `ru`; without it the page follows the browser |
| `folders` | only for the Mac collectors: folders to read instead of the usual ones, by the variable names in the [README](../README.md#supported-tools), where a tool takes several folders they are separated by `:`, such as `"TALLY_CODEX_DIR": "~/.codex:~/.codex-2"` |

## 2. Start the hub

Put your Tailscale login in the third line: it is the only one let in.

```sh
sudo useradd --system --home-dir /var/lib/tally --shell /usr/sbin/nologin tally
sudo install -d -m 755 /etc/tally
echo 'TALLY_OWNER_LOGIN=you@example.com' | sudo tee /etc/tally/tally.env
sudo cp contrib/systemd/tally.service.example /etc/systemd/system/tally.service
sudo systemctl enable --now tally
sudo tailscale serve --bg --https=8452 unix:/run/tally/http.sock
```

The page is now at the address in `origin`, still empty.

## 3. Send from each machine

Clone the repository there too and put the same `hub.json` into it.

**Mac** (needs Python 3.10 or newer, for example from Homebrew):

```sh
sh contrib/install-mac.sh laptop https://server.your-net.ts.net:8452
```

This installs a job that runs every ten minutes at low priority and then exits. `--rollback` goes back to the version before, `--uninstall` stops it. Its log is `~/.local/share/tally/logs/collect.log`.

**Linux**: add this line with `crontab -e`, with the folder you cloned to:

```
*/10 * * * * nice python3 "$HOME/tally/collect.py" --push https://server.your-net.ts.net:8452 --device desktop
```

**The server itself**, if you also use AI tools there: it hands its counts over as files, which the user `tally` may read.

```sh
sudo install -d -o "$USER" -g tally -m 2750 /var/lib/tally-collect /var/lib/tally-collect/out
```

```
*/10 * * * * umask 027; TALLY_DATA_DIR="$HOME/.local/share/tally" nice python3 /opt/tally/collect.py --out /var/lib/tally-collect/out
```

The first run reads all logs and can take a few minutes. The formats are in [protocol.md](./protocol.md).

## Good to know

- The hub never deletes rows, so its history outlives the logs of the tools. Back up `/var/lib/tally/tally.db`.
- Update the hub before the machines: `sudo git -C /opt/tally pull && sudo systemctl restart tally`. On a Mac, pull and run `install-mac.sh` again.
