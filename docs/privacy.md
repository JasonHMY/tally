# Privacy

No account and no advertising. Your conversations, project names, token counts and costs are never sent to us. The apps we publish send us a small amount of anonymous [usage data](#usage-data) to improve Tally; it can be turned off in Settings.

**What it reads.** The logs that your coding tools (Claude Code, Codex and others) keep in your home folder. It never changes them. If a script keeps a ledger of its headless runs (`~/.agents/ledger/dispatch-*.jsonl`), Tally reads it too and takes only the time, the tool, the model, the tokens and the cost. A database that its tool is not using at that moment is read from a copy in the temporary folder, which is deleted right after. It does not open sign-in files. Of one tool, Kimi, it also opens the settings (`config.toml`, `kimi.json`), and takes only the name of the model and the project folders from them. Of Mux it also opens `config.json`, and takes only the project folders and the names of its workspaces. Some tools keep their usage in a database that also holds other things (Cherry Studio: your keys as well; Open WebUI: the chats of everybody who uses that server); of these Tally reads only the columns with the usage, the names and the project folders.

How full your plans are is not asked for over the network either. It comes from what the tools have noted themselves: the logs of Codex, one entry (`cachedUsageUtilization`) in the settings of Claude Code (`~/.claude.json`), and, if you use them, the usage cache of T3 Code (`~/.t3/caches`) and the history of CodexBar. Only the percentages, the times and the names of the plan and of a model with a limit of its own are taken, never the account.

**What it keeps.** For each call: when, which tool and model, how many tokens, how long, and what the tool said it cost. For each session: its title and project folder. No conversations, no prompts, no code. All of it is in a database on your own machine.

**What leaves your machine.** The [usage data](#usage-data) below and, if you set up [a hub of your own](./hub.md) for several machines, the following. Each of them sends the same facts, the ids of the calls and sessions, how full your plans are, and the name you gave the machine to the address you chose, and to nobody else. A machine that [may not send itself](./hub.md#4-a-machine-that-may-not-send) hands the same facts over SSH to another of yours, which sends them. The Mac app opens another Tally page only if you type its address in Settings.

**Deleting it.** The Mac app keeps its database in `~/Library/Application Support/Tally`, errors in `~/Library/Logs/Tally.log`, and its settings, with any usage data that has not been sent yet, in `~/Library/Preferences/com.jasonhmy.tally.plist`. For its widgets it leaves the last numbers (cost and tokens of each day, how full your plans are), the address of the page they come from and the colours you picked in the folder `~/Library/Group Containers` that ends in `com.jasonhmy.tally`. Versions up to 2.3 also left `~/Library/WebKit/com.jasonhmy.tally` and `~/Library/Caches/com.jasonhmy.tally`. The one from the App Store keeps the rest in its container, `~/Library/Containers/com.jasonhmy.tally`. Delete these after quitting the app and nothing of it is left. As long as you use Tally, it reads the logs again and fills its database again.

## Usage data

Only the Mac and iPhone apps that we package and publish send it: the one from the App Store and the Mac download. Apps you build yourself, development builds, the web page, your own hub, and the job that collects for it send nothing.

**When it starts.** Nothing is sent before you say yes, in one of two ways. The first is a button that goes on from the first screen, under which it says that doing so agrees to this policy and to anonymous usage statistics: “Start Counting” or “View Example Data” on the Mac, “Continue” on the iPhone and iPad, and “Skip” in the corner; where the Mac app asks for your home folder, also “Allow Access…” and “Look at example data first”. Sending starts with that press. The second, if you already had the app or see no first screen, is “OK” on the line over your numbers. The line stays until you press it, holds nothing up, and neither waiting nor opening Settings is a yes. On both screens the words about the statistics open the switch and what is sent.

On the iPhone and iPad the address of your page is typed after that press. If it does not work, all that is said about it is the name of the step (that connecting failed), never the address or the reason.

In the European Union and the European Economic Area (going by the region set on the device) it is off, nothing asks, and turning it on in Settings is the yes.

**What is sent.** With every report: the version number of its format, the version of the app, the major version of the system, whether it is a Mac, an iPhone or an iPad, the language of the interface (one of ten, or “other”) and the date, without the time of day. Then one of three things:

- A step of the first setup that was reached, once (and once more if you have turned the statistics off and on again since, for turning them off also deletes the note of what was sent): for example that the first screen was shown, that access was allowed or not, that the first numbers appeared.
- For each day the app was running (also a Mac that only showed its number in the menu bar): whether it is the first such day of the week and of the month; roughly how long ago you installed it and how often you opened it; which pages, time ranges, menu bar items, widgets, theme color and light or dark setting you use; and whether it opens at login. When it reads this Mac’s own logs also: roughly how many tools there are (never which), the names of the models you used that are on the built-in price list ([prices.json](../prices.json)), sent together in that one report, of any others only roughly how many, the refresh interval you picked and roughly how long the start took.
- That a certain kind of thing failed (such as reading a log), at most once a day for each kind, without any error message.

**Another Tally page.** When the app shows the numbers of another page (a hub, or another machine of yours; the iPhone always does), only that such a page was used is noted: none of its models, tools, machines or settings.

**Example data** is not counted in the statistics; that you looked at it is still noted.

Every field and every value it can have is in [reports/report-list.json](../reports/report-list.json); the server refuses anything else. **View What Is Sent** in Settings shows what is waiting to be sent and what is kept of today, as it would be sent at that moment. It is usually one report a day, a few more on the first.

**What is never sent.** Conversations, titles, project names or paths, token counts or costs, which tools you have, accounts, keys, your IP address as part of a report, your location, anything you have typed, and any identifier of you or your device.

**Where it goes.** To a small server of ours in Sydney. The request passes through Cloudflare, which sees your IP address and handles the request under [its own rules](https://www.cloudflare.com/privacypolicy/); we cannot promise that it keeps nothing. What is in front of our server passes on to it only what says how long and what kind the report is, and our server writes no log of requests and keeps no IP address.

**What is kept.** No report is stored. As one arrives, each value in it is added to a count for its day, by kind of report, kind of device and version of the app, and the report is gone. Only these daily totals are kept, so which values came in the same report cannot be told afterwards. Nobody else is given the data, and it is not used for advertising or tracking. [The code of the server](../reports/) is in this repository.

**Turning it off.** The switch “Share usage data” in Settings, also behind the words about the statistics on the first screen. It stops sending and deletes what is waiting. What has already arrived is part of the daily totals and cannot be taken back.

Questions: [open an issue](https://github.com/JasonHMY/tally/issues).

Last changed: 30 December 2026
