# Privacy

Tally collects nothing. There is no account, no analytics, no advertising and no server of ours.

**What it reads.** The logs that your coding tools (Claude Code, Codex and others) keep in your home folder. It never changes them. If a script keeps a ledger of its headless runs (`~/.agents/ledger/dispatch-*.jsonl`), Tally reads it too and takes only the time, the tool, the model, the tokens and the cost. A database that its tool is not using at that moment is read from a copy in the temporary folder, which is deleted right after. It does not open sign-in files. Of one tool, Kimi, it also opens the settings (`config.toml`, `kimi.json`), and takes only the name of the model and the project folders from them. Of Mux it also opens `config.json`, and takes only the project folders and the names of its workspaces. Some tools keep their usage in a database that also holds other things (Cherry Studio: your keys as well; Open WebUI: the chats of everybody who uses that server); of these Tally reads only the columns with the usage, the names and the project folders.

How full your plans are is not asked for over the network either. It comes from what the tools have noted themselves: the logs of Codex, one entry (`cachedUsageUtilization`) in the settings of Claude Code (`~/.claude.json`), and, if you use them, the usage cache of T3 Code (`~/.t3/caches`) and the history of CodexBar. Only the percentages, the times and the names of the plan and of a model with a limit of its own are taken, never the account.

**What it keeps.** For each call: when, which tool and model, how many tokens, how long, and what the tool said it cost. For each session: its title and project folder. No conversations, no prompts, no code. All of it is in a database on your own machine.

**What leaves your machine.** Nothing, unless you set up [a hub of your own](./hub.md) for several machines. Then each of them sends the same facts, the ids of the calls and sessions, how full your plans are, and the name you gave the machine to the address you chose, and to nobody else. The Mac app opens another Tally page only if you type its address in Settings.

**Deleting it.** The Mac app keeps its database in `~/Library/Application Support/Tally`, errors in `~/Library/Logs/Tally.log`, and its settings in `~/Library/Preferences/com.jasonhmy.tally.plist`. For its widgets it leaves the last numbers (cost and tokens of each day, how full your plans are), the address of the page they come from and the colours you picked in the folder `~/Library/Group Containers` that ends in `com.jasonhmy.tally`. Versions up to 2.3 also left `~/Library/WebKit/com.jasonhmy.tally` and `~/Library/Caches/com.jasonhmy.tally`. The one from the App Store keeps the rest in its container, `~/Library/Containers/com.jasonhmy.tally`. Delete these after quitting the app and nothing of it is left. As long as you use Tally, it reads the logs again and fills its database again.

Questions: [open an issue](https://github.com/JasonHMY/tally/issues).

Last changed: 29 December 2026
