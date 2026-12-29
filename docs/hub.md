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

This installs a job at low priority that sends every ten minutes, or as often as is picked on the page ([How often](#how-often)). `--rollback` goes back to the version before, `--uninstall` stops it. Its log is `~/.local/share/tally/logs/collect.log`.

**Linux**: add this line with `crontab -e`, with the folder you cloned to:

```
*/10 * * * * nice python3 "$HOME/tally/collect.py" --push https://server.your-net.ts.net:8452 --device desktop
```

That line sends every ten minutes whatever is picked on the page. To follow the setting, start it every minute with `--when-due` instead: `* * * * *` and the same command with `--when-due` at its end.

**The server itself**, if you also use AI tools there: it hands its counts over as files, which the user `tally` may read.

```sh
sudo install -d -o "$USER" -g tally -m 2750 /var/lib/tally-collect /var/lib/tally-collect/out
```

```
*/10 * * * * umask 027; TALLY_DATA_DIR="$HOME/.local/share/tally" nice python3 /opt/tally/collect.py --out /var/lib/tally-collect/out
```

The first run reads all logs and can take a few minutes. The formats are in [protocol.md](./protocol.md).

## 4. A machine that may not send

A machine that is a tagged device in Tailscale, or that for any other reason does not reach the hub as you, can still be on the page. Do not let more people or devices in for it. Another machine of yours, which already sends and is always on, fetches its counts over SSH and sends them under its name. The only thing it needs is to reach it with `ssh` without a password prompt. In the example it is `desktop` that fetches and `spare` that is fetched from.

Add the machine to `hub.json`, on the hub first (`{ "id": "spare", "label": "Spare", "stale_hours": 6 }`), and restart it. Then, in a checkout on **the machine that may not send** (Linux or macOS, Python 3.10 or newer):

```sh
sh contrib/install-handover.sh
```

This puts the program into `~/.local/share/tally/releases/`, counts once with it, and then points `current` at it. If the count does not go through, or `hub.json` cannot be read, the script fails and nothing changes; if it says that a run is counting, run it again a few minutes later. No job runs there: the other machine starts it. It can be run again at any time, for instance after the machine was set up anew: what is in the logs is counted again, and the hub takes nothing away for what is not. `--rollback` goes back to the version before, `--uninstall` takes `current` away. The usual folders are read there, not the `folders` of `hub.json`.

Both install scripts write a version folder under `releases/` only once, since another job may be running from it. Its name is the commit and a sum of `hub.json` (`default` without one): the same commit with another list goes into a folder of its own.

When a step of `install-mac.sh` fails after it has stopped the job, it puts back what was there, starts that again and says so. If it could not confirm that the job is running, it says that instead: run it again. What was there before is kept in the job's folder as `undo/` until the change is through, so after a run that was killed half way, the next one (install, `--rollback` or `--uninstall`) puts that back first and then does what it was asked. An upgrade that was killed is thereby undone, so a `--rollback` right after it goes one version further back than the one that was just restored. To end up on that one, run the install again and then `--rollback`.

On **the machine that sends** (a Mac), with a checkout of the same version and the same `hub.json`:

```sh
ssh -T -o BatchMode=yes user@spare 'test -f .local/share/tally/current/collect.py'   # has to succeed without a question
sh contrib/install-mac.sh spare https://server.your-net.ts.net:8452 --from user@spare
```

If `ssh` needs settings of their own to get there without a question, put them into a file and add `--ssh-config /full/path/to/it` (and `-F` to the test above). The file is named, not copied.

A second job does it, as often as the first one sends; the one that sends this Mac's own usage is not touched. Its log is `~/.local/share/tally/relay/spare/logs/collect.log`. `--rollback spare` and `--uninstall spare` are for this job alone. On another system, run `collect.py --push … --device spare --from user@spare` the way you run the collector there.

When another machine takes over the sending, stop the job on the old one (`--uninstall spare`) before you install it on the new one. With two of them sending for the same machine the numbers stay right, but each keeps sending everything again.

Before you go back to an older version (`--rollback`), let the newer one finish a run whose log line ends in `ok`. An older one does not know a session whose title and folder both wait to be taken back, and may leave one of them at the hub.

The log says why a run sent nothing. `waiting=` is no fault, the next run makes up for it:

| in the log | what it means |
| --- | --- |
| `waiting=cannot-reach-the-other-machine` | off, asleep, no network, or `ssh` wants a password. If it stays, the page says after `stale_hours` that the machine is silent |
| `waiting=the-other-machine-takes-long` | more than 120 seconds. The count goes on there |
| `waiting=the-other-machine-is-still-counting` | the run before is not done |
| `failed=fetch-the-other-machine-could-not-count` | `ssh` got there, the program did not run through: is it installed? `ssh user@spare 'python3 -I -B .local/share/tally/current/collect.py --hand-over >/dev/null'` says more |
| `failed=fetch-bad-answer-from-the-other-machine` | what came back was not whole, or a shell start-up file there prints something |
| `failed=fetch-the-other-machine-runs-another-version` | install the same version on both |
| `failed=fetch-the-answer-from-the-other-machine-is-too-large` | more than the fetcher takes ([protocol.md](./protocol.md)). Nothing of it is stored; it stays so until the database there is looked at |
| `failed=push-hub-does-not-list-this-machine` | `hub.json` on the hub lacks the id: nothing is lost, it is sent once it is there |

## How often

The settings of the page say how often the numbers are to be new, from 30 seconds to an hour. Where nobody has picked, it is ten minutes. The hub tells every sender in its answers, so a sender hears of another choice at its next request: with new calls after the old interval at the latest, with none within ten minutes (or the old interval, if that is longer).

- The Mac job starts every minute with `--when-due`. It ends at once unless a round is due or nearly due, waits for the second, and stays for up to an hour while rounds are close together.
- A round is followed by at least three times its own length of rest, also when it failed: where a round takes 25 seconds, a machine sends every 100 seconds at the most, whatever is picked.
- With nothing new, it only says every ten minutes that it is there (the page's last sync has that grain). What is left of each plan is sent when it has changed.
- The hub may use an answer it has added up for 20 seconds after new calls have come. What somebody changes on the page shows at once.
- A page or app that stays open hears of a choice made on another device with its next numbers.
- A hub from before this setting says nothing of it, and the machines are back at ten minutes. A collector from before it ignores what the hub says. `--rollback` to such a version brings back its ten-minute job.
- Run by hand, without `--when-due`, `collect.py` runs at once.

The server's own counts, handed over as files, stay as often as its crontab says.

## Good to know

- The hub never deletes rows, so its history outlives the logs of the tools. Back up `/var/lib/tally/tally.db`.
- Update a machine that is fetched from before the one that fetches, both to the same version.
- Update the hub before the machines: `sudo git -C /opt/tally pull && sudo systemctl restart tally`. On a Mac, pull and run `install-mac.sh` again.
