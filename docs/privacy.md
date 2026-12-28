# Privacy

Tally collects nothing. There is no account, no analytics, no advertising and no server of ours.

**What it reads.** The logs that your coding tools (Claude Code, Codex and others) keep in your home folder. It never changes them. It does not open sign-in files. Of one tool, Kimi, it also opens the settings (`config.toml`, `kimi.json`), and takes only the name of the model and the project folders from them.

**What it keeps.** For each call: when, which tool and model, how many tokens, how long, and what the tool said it cost. For each session: its title and project folder. No conversations, no prompts, no code. All of it is in a database on your own machine.

**What leaves your machine.** Nothing, unless you set up [a hub of your own](./hub.md) for several machines. Then each of them sends the same facts, the ids of the calls and sessions and the name you gave the machine to the address you chose, and to nobody else. The Mac app opens another Tally page only if you type its address in Settings.

**Deleting it.** The Mac app keeps its database in `~/Library/Application Support/Tally`, errors in `~/Library/Logs/Tally.log`, and its settings in `~/Library/Preferences/com.jasonhmy.tally.plist`, `~/Library/WebKit/com.jasonhmy.tally` and `~/Library/Caches/com.jasonhmy.tally`. The one from the App Store keeps all of that in its container, `~/Library/Containers/com.jasonhmy.tally`. Delete these after quitting the app and nothing of it is left. As long as you use Tally, it reads the logs again and fills its database again.

Questions: [open an issue](https://github.com/JasonHMY/tally/issues).

Last changed: 28 December 2026
