<p align="center"><img src="./web/icon.svg" width="96" alt="" /></p>

<h1 align="center">Tally</h1>

<p align="center">What your AI coding tools use: tokens, cost at API prices, speed, and the exact model that answered.<br />
Counted on your own machine, from the logs that are already there.</p>

<p align="center"><a href="./README.zh-CN.md">中文</a> · All your machines on one page · Mac app and web · Ten languages · No account, no dependencies</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/screenshots/overview-dark.webp" />
  <img alt="The overview: cost per day and model over a week (made-up data)" src="./docs/screenshots/overview-light.webp" />
</picture>

## Start

**Mac app.** Build it from a clone with `sh mac/build.sh` (macOS 15 or newer, with Xcode and [uv](https://docs.astral.sh/uv/)), then open `mac/build/Tally.app`. Today's figure is in the menu bar, the details are one click away.

**In the browser**, on macOS or Linux, with [uv](https://docs.astral.sh/uv/):

```sh
# the page is at http://127.0.0.1:8787
uvx --python 3.14 --from git+https://github.com/JasonHMY/tally tally

# the same with made-up data
uvx --python 3.14 --from git+https://github.com/JasonHMY/tally tally --demo
```

Or without uv: clone the repository and run `./run.sh`. It needs Python 3.10 or newer and nothing else; only the old sessions that Codex has compressed (`.jsonl.zst`) need Python 3.14 or the `zstd` command.

The first start reads all logs once, which can take a few minutes. After that only new lines are read.

## Several machines, one page

<p align="center"><img src="./docs/screenshots/film.webp" width="480" alt="Three machines and their counts become one total in the menu bar; the panel shows all of them together, then only one (made-up data)" /></p>

A laptop, a desktop, a server: each has its own logs, and none knows what the others used. With Tally they make one count.

- A small collector on each machine sends its numbers every ten minutes to a hub on a server of yours.
- The page shows all machines together or one at a time.
- A call that two machines have in their logs is counted once.
- A machine that has been silent for too long is named, so a missing one is not taken for a cheap day.
- The hub is only reachable in your own [Tailscale](https://tailscale.com) network.

[How to set it up](./docs/hub.md). One machine needs none of this.

## What it shows

- **Overview**: cost, tokens, speed and time to the first token, by hour or day, for each company and model.
- **Limits**: what is left of each plan, when it starts again, and whether it will last until then at this pace. For Claude Code and Codex by itself; for others where [T3 Code](https://github.com/pingdotgg/t3code) or [CodexBar](https://github.com/steipete/CodexBar) runs on the same machine.
- **Models**: the model ID each answer was signed with.
- **Sessions** and **Calls**: which conversation and project used how much, down to the single request.
- **Cache**: how much of the input came from the cache, and what the rest costs.

### The exact model

![Three model IDs marked as new, trial and variant (made-up data)](./docs/screenshots/share-models.webp)

You ask for a model by one name; the answer often carries a more exact one. Tally keeps both, with the effort where the tool records it, and lists what is new, what calls itself a trial or preview, and what differs from the usual name. When another model answered than the one you asked for, it says so.

It can only show what a tool writes into its log. A provider that changes a model without changing its ID stays invisible.

### In the menu bar

![What is left of a plan in the menu bar, and the panel under it (made-up data)](./docs/screenshots/share-mac.webp)

The app shows the same numbers with the controls of the system. It reads the logs itself, or takes the numbers of another machine. See [mac/](./mac/README.md).

### iPhone and widgets

What is left of your plans and what you have used, as widgets on the home screen, the lock screen and the desktop of the Mac, each in five styles. The app for iPhone and iPad shows all of it, from your hub. You build it yourself with Xcode: [ios/](./ios/README.md).

## Privacy

- The logs are only read, never changed.
- On one machine nothing leaves it: the page is served on `127.0.0.1` and loads nothing from the internet.
- With a hub, a machine sends times, IDs, tool and model names, numbers, conversation titles (some tools write a one-line summary as the title), project folders and how full your plans are, never the conversation itself. [The exact format](./docs/protocol.md).

## Languages

English, 简体中文, 繁體中文, 日本語, 한국어, Español, Français, Deutsch, Português (Brasil) and Русский, in the page and in the apps, with numbers and dates as each of them writes them. The page starts in the language of your browser. [Correcting or adding one](./CONTRIBUTING.md#languages).

## Prices

The cost is what the same tokens would cost at the providers' API prices, not what your subscription charges. Prices are in [`prices.json`](./prices.json), in dollars per million tokens, and can be changed on the page. A model without a price is shown as such and never counted as free.

## Supported tools

Claude Code, Codex, Cursor, Antigravity, Gemini CLI, Copilot CLI, Grok CLI, OpenCode, Cline, Roo Code, Kilo Code, Amp, Factory Droid, Devin, Goose, Kimi Code, Qwen Code, Mistral Vibe, OpenClaw, Hermes, Pi, OMP, DS Bot and GrokBot.

<details>
<summary>Where each one's log is, and how to point Tally somewhere else</summary>

| Tool | Default paths | Environment variables |
| --- | --- | --- |
| Claude Code | `~/.claude/projects`, `$XDG_CONFIG_HOME/claude/projects`, OpenBot's account folders | `CLAUDE_CONFIG_DIR`, `TALLY_CLAUDE_DIR` |
| Codex | `~/.codex/sessions`, `archived_sessions` (`.jsonl`, `.zst`), OpenBot's account folders, T3 Code's samples | `CODEX_HOME`, `TALLY_CODEX_DIR` |
| Antigravity | `~/.gemini/antigravity/brain`, `~/.gemini/antigravity-cli/brain`, T3 ACP | `TALLY_ANTIGRAVITY_DIRS`, `T3_USERDATA_DIR` |
| Grok CLI | `~/.grok/sessions/*/*/updates.jsonl`, OpenBot's account folders | `TALLY_GROK_DIR` |
| Gemini CLI | `~/.gemini/tmp/*/chats/session-*.json(l)` | `GEMINI_CLI_HOME`, `TALLY_GEMINI_DIR` |
| Qwen Code | `~/.qwen/tmp/*/chats/session-*.json(l)` | `QWEN_CODE_HOME`, `TALLY_QWEN_DIR` |
| Kimi Code | `~/.kimi-code/sessions/**/wire.jsonl`, `~/.kimi/sessions/**/wire.jsonl` | `KIMI_CODE_HOME`, `TALLY_KIMI_DIRS` |
| Devin | `$XDG_DATA_HOME/devin/cli/sessions.db` (incl. Windows AppData) | `TALLY_DEVIN_DB` |
| DS Bot | `~/.dsbot/data/bot/usage.sqlite`, `~/Agent/dsbot/data/bot/usage.sqlite` | `TALLY_DSBOT_DB` |
| Pi | `~/.pi/agent/sessions/**/*.jsonl` | `PI_CODING_AGENT_SESSION_DIR`, `PI_CODING_AGENT_DIR`, `TALLY_PI_DIR` |
| OMP | `~/.omp/agent/sessions/**/*.jsonl` | `OMP_CODING_AGENT_SESSION_DIR`, `OMP_CODING_AGENT_DIR`, `TALLY_OMP_DIR` |
| Amp | `$XDG_DATA_HOME/amp/threads/*.json` | `AMP_DATA_DIR`, `TALLY_AMP_DIRS` |
| Factory Droid | `~/.factory/sessions/**/<uuid>.jsonl` & `.settings.json` | `FACTORY_HOME`, `TALLY_DROID_DIRS` |
| OpenCode | `$XDG_DATA_HOME/opencode/opencode.db` / `storage/message/` | `OPENCODE_DATA_DIR`, `TALLY_OPENCODE_DB` |
| OpenClaw | `~/.openclaw/agents/*/sessions/*.jsonl` | `OPENCLAW_STATE_DIR`, `OPENCLAW_HOME`, `TALLY_OPENCLAW_DIRS` |
| Copilot CLI | `~/.copilot/session-state/*/events.jsonl` | `COPILOT_HOME`, `TALLY_COPILOT_DIRS` |
| Cline / Roo / Kilo | VS Code & fork `globalStorage/*/tasks` | `TALLY_CLINE_DIRS`, `TALLY_ROO_DIRS`, `TALLY_KILO_DIRS` |
| Mistral Vibe | `~/.vibe/logs/session/*/meta.json` | `VIBE_HOME`, `TALLY_VIBE_DIRS` |
| Goose | `$XDG_DATA_HOME/goose/sessions/sessions.db` | `GOOSE_PATH_ROOT`, `TALLY_GOOSE_DB` |
| Hermes | `~/.hermes/state.db`, `~/.hermes/profiles/*/state.db` | `HERMES_HOME`, `TALLY_HERMES_DB` |
| Cursor / GrokBot | `~/.t3/userdata/usage-cursor-account-cache-v2.json` | `TALLY_CURSOR_CACHE`, `T3_USERDATA_DIR` |

</details>

Something missing? [Adding a tool](./CONTRIBUTING.md#adding-a-tool) takes one file.

## Credits

Tally is built on [TokenView](https://github.com/Fei2411/TokenView), which found out how to read most of these logs. See [NOTICE](./NOTICE). [Apache License 2.0](./LICENSE).
