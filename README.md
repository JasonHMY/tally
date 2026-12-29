<p align="center"><img src="./web/icon.svg" width="96" alt="" /></p>

<h1 align="center">Tally</h1>

<p align="center">What your AI coding tools use: tokens, cost at API prices, speed, and the exact model that answered.<br />
Counted on your own machine, from the logs that are already there.</p>

<p align="center"><a href="./README.zh-CN.md">中文</a> · All your machines on one page · Mac app and web · Ten languages · No account, no dependencies</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/screenshots/overview-dark.webp" />
  <img alt="The overview: total tokens and API value, daily trend, a few companies, and the rest one click away (made-up data)" src="./docs/screenshots/overview-light.webp" />
</picture>

## Start

**Mac app.** [Download it](https://github.com/JasonHMY/tally/releases/latest), unzip it and move Tally to Applications. It needs macOS 15 or newer and a Mac with Apple silicon, and is signed and notarized. Today's figure is in the menu bar, the details are one click away. To build it yourself, run `sh mac/build.sh` in a clone, with Xcode and [uv](https://docs.astral.sh/uv/) installed.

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

A laptop, a desktop, a server: each has its own logs, and none knows what the others used. With Tally they make one count.

- A small collector on each machine sends its numbers to a hub on a server of yours: every ten minutes, or as often as you pick in the settings of the page.
- The page shows all machines together or one at a time.
- A call that two machines have in their logs is counted once.
- A machine that has been silent for too long is named, so a missing one is not taken for a cheap day.
- The hub is only reachable in your own [Tailscale](https://tailscale.com) network.

[How to set it up](./docs/hub.md). One machine needs none of this.

## What it shows

<p align="center"><img src="./docs/screenshots/film.webp" width="480" alt="The calls of all tools are counted and laid out by day; then the panel in the menu bar opens with today’s usage, the speed of the models and what is left of each plan (made-up data)" /></p>

The Overview starts quiet: the total (tokens and API value), the trend over time, a few companies, and the rest one click away. Click a company to expand its models, or open any full page from the rows beside it (you can also pin any part onto the Overview in Settings):

- **Overview**: tokens, API value, speed, and time to the first token, by hour or day, for each company and model.
- **Limits**: what is left of each plan, when it resets, and whether it will last until then at this pace. For Claude Code and Codex by itself; for others where [T3 Code](https://github.com/pingdotgg/t3code) or [CodexBar](https://github.com/steipete/CodexBar) runs on the same machine.
- **Models**: pick one figure (tokens, API value, speed, first token) and compare the models by it; open a model for its trend, its prices and the exact IDs that were returned.
- **Sessions** and **Calls**: which conversation and project used how much, down to the single request.
- **Cache**: how much of the input came from the cache, and what the rest costs.
- **Machines** and **Tools**: usage per machine and per tool, plus a live list of which tools can be read.

![The models compared by speed, fastest first (made-up data)](./docs/screenshots/share-models.webp)

### The exact model

You ask for a model by one name; the answer often carries a more exact one. Tally keeps both, with the effort where the tool records it, and lists under “New and unusual IDs” what is new, what calls itself a trial or preview, and what differs from the usual name. When another model answered than the one you asked for, it says so.

It can only show what a tool writes into its log. A provider that changes a model without changing its ID stays invisible.

### In the menu bar

![What is left of a plan in the menu bar, and in the panel under it every plan with the time until it resets (made-up data)](./docs/screenshots/share-mac.webp)

The app shows the same numbers with the controls of the system. It reads the logs itself, or takes the numbers of another machine. The menu bar item can be the icon, the cost, the tokens, what is left of a plan, or any of them together; the ground (glass by default), the theme color and light or dark are in the settings. See [mac/](./mac/README.md).

### iPhone and widgets

What is left of your plans and what you have used, as widgets on the home screen, the lock screen and the desktop of the Mac, each in five styles. The app for iPhone and iPad shows all of it, from your hub. You build it yourself with Xcode: [ios/](./ios/README.md).

## Privacy

- The logs are only read, never changed.
- On one machine the page is served on `127.0.0.1` and loads nothing from the internet. Conversations, project names, token counts and amounts are not sent to us.
- The apps we publish share anonymous usage data to improve Tally, once you have said yes on the first screen or on the line that asks. It is on by default (off in the EU and EEA) and can be turned off in Settings. The web page, your hub and apps you build yourself send none. [What is sent](./docs/privacy.md#usage-data).
- With a hub, a machine sends times, IDs, tool and model names, numbers, conversation titles (some tools write a one-line summary as the title), project folders and how full your plans are, never the conversation itself. [The exact format](./docs/protocol.md).

## Languages

English, 简体中文, 繁體中文, 日本語, 한국어, Español, Français, Deutsch, Português (Brasil) and Русский, in the page and in the apps, with numbers and dates as each of them writes them. The page starts in the language of your browser. [Correcting or adding one](./CONTRIBUTING.md#languages).

## How it counts

Tokens are the sum of uncached input, cache read, cache write, and output (with reasoning counted inside output).
Streaming copies, forks, resumed sessions, restarted counters, and duplicates across tools or machines are deduplicated so each call counts once.
Cost uses official API list prices per call, except where a tool reports a provider-billed cost directly; see [How Tally Counts](./docs/counting.md) for every rule and a 30-case comparison with other trackers.

## Prices

The cost is what the same tokens would cost at the providers' API prices, not what your subscription charges. [`prices.json`](./prices.json) covers 231 models across 30 providers, in dollars per million tokens, each with the page it was read on and the day, and can be changed on the page. Long prompts, fast and flex modes, prices that change on a date, and DeepSeek's cheaper hours are charged call by call as the makers list them; a price published only in yuan is converted at the central parity rate of the day of each call. A model without a price is shown as such and never counted as free.

## Supported tools

Tally reads **44 tools** from local logs (27 exact and 17 partial; 20 more are listed as unreadable in the app and in [docs/counting.md](./docs/counting.md#5-tools)):

Amp, Antigravity, Auggie, Cherry Studio, Claude Code, Cline, CodeBuddy, Codex, Command Code, Copilot (VS Code), Copilot CLI, Cursor, DeepSeek Harness, Devin, DS Bot, Factory Droid, Gemini CLI, Goose, Grok, GrokBot, Hermes, iFlow CLI, Junie, Kilo CLI, Kilo Code, Kimi Code, MiCode, MiniMax Code, Mistral Vibe, Mux, OMP, Open WebUI, OpenClaw, OpenCode, Pi, Qoder, Qoder CN, Qwen Code, Roo Code, Step Code, WorkBuddy, ZCode, Zed, and Zoo Code.

<details>
<summary>Where each one's log is, and how to point Tally somewhere else</summary>

| Tool | Default paths | Environment variables |
| --- | --- | --- |
| Amp | `$XDG_DATA_HOME/amp/threads/*.json` | `AMP_DATA_DIR`, `TALLY_AMP_DIRS` |
| Antigravity | `~/.gemini/antigravity/brain`, `~/.gemini/antigravity-cli/brain`, T3 ACP | `TALLY_ANTIGRAVITY_DIRS`, `T3_USERDATA_DIR` |
| Auggie | `~/.augment/sessions-v2/**`, `~/.augment/sessions/*.json` | `AUGGIE_CODING_AGENT_DIR`, `AUGMENT_CACHE_DIR`, `TALLY_AUGGIE_DIR` |
| Cherry Studio | `<userData>/CherryStudio/Data/{cherrystudio.sqlite,Agents/.claude/projects}` | `TALLY_CHERRYSTUDIO_DIR` |
| Claude Code | `~/.claude/projects`, `$XDG_CONFIG_HOME/claude/projects`, Claude Desktop, OpenBot | `CLAUDE_CONFIG_DIR`, `TALLY_CLAUDE_DIR` |
| Cline / Roo / Kilo / Zoo Code | VS Code & fork `globalStorage/*/tasks`, `~/.cline/data/sessions` | `CLINE_DATA_DIR`, `CLINE_DIR`, `TALLY_CLINE_DIRS`, `TALLY_ROO_DIRS`, `TALLY_KILO_DIRS`, `TALLY_ZOO_DIRS` |
| CodeBuddy / WorkBuddy | `~/.codebuddy/projects`, `~/.workbuddy/projects` | `CODEBUDDY_CONFIG_DIR`, `WORKBUDDY_CONFIG_DIR`, `TALLY_CODEBUDDY_DIR`, `TALLY_WORKBUDDY_DIR` |
| Codex | `~/.codex/sessions`, `archived_sessions` (`.jsonl`, `.zst`), Xcode, OpenBot, T3 samples | `CODEX_HOME`, `TALLY_CODEX_DIR` |
| Command Code | `~/.commandcode/projects/*/*.jsonl` | `TALLY_COMMANDCODE_DIR` |
| Copilot (VS Code) | VS Code & fork `chatSessions/*.jsonl` (`.json`) | `TALLY_COPILOT_VSCODE_DIRS` |
| Copilot CLI | `~/.copilot/session-state/*/events.jsonl` | `COPILOT_HOME`, `TALLY_COPILOT_DIRS` |
| Cursor / GrokBot | `~/.t3/userdata/usage-cursor-account-cache-v2.json` | `TALLY_CURSOR_CACHE`, `T3_USERDATA_DIR` |
| DeepSeek Harness | `~/.dsh/sessions/*/*/session*.jsonl(.zstd)` | `DSH_HOME`, `TALLY_DSH_DIR` |
| Devin | `$XDG_DATA_HOME/devin/cli/sessions.db` (incl. Windows AppData) | `TALLY_DEVIN_DB` |
| DS Bot | `~/.dsbot/data/bot/usage.sqlite`, `~/Agent/dsbot/data/bot/usage.sqlite` | `TALLY_DSBOT_DB` |
| Factory Droid | `~/.factory/sessions/**/<uuid>.jsonl` & `.settings.json` | `FACTORY_HOME`, `TALLY_DROID_DIRS` |
| Gemini CLI | `~/.gemini/tmp/*/chats/session-*.json(l)` & `chats/*/*.jsonl` | `GEMINI_CLI_HOME`, `TALLY_GEMINI_DIR` |
| Goose | `$XDG_DATA_HOME/goose/sessions/sessions.db` | `GOOSE_PATH_ROOT`, `TALLY_GOOSE_DB` |
| Grok | `~/.grok/sessions/*/*/updates.jsonl`, OpenBot | `TALLY_GROK_DIR` |
| Hermes | `~/.hermes/state.db`, `~/.hermes/profiles/*/state.db` | `HERMES_HOME`, `TALLY_HERMES_DB` |
| iFlow CLI | `~/.iflow/projects/*/*.jsonl` | `IFLOW_HOME`, `TALLY_IFLOW_DIR` |
| Junie | `~/.junie/sessions/*/events.jsonl` | `JUNIE_HOME`, `TALLY_JUNIE_DIR` |
| Kilo CLI | `$XDG_DATA_HOME/kilo/kilo.db` | `KILO_DB`, `TALLY_KILO_CLI_DIR` |
| Kimi Code | `~/.kimi-code/sessions/**/wire.jsonl`, `~/.kimi/sessions/**/wire.jsonl` | `KIMI_CODE_HOME`, `TALLY_KIMI_DIRS` |
| MiCode | `$XDG_DATA_HOME/mimocode/mimocode.db` | `MIMOCODE_DB`, `MIMOCODE_HOME`, `TALLY_MICODE_DIR` |
| MiniMax Code | `<data>/v2/sessions/YYYY/MM/DD/*/messages.jsonl` | `MAVIS_DATA_DIR`, `MINIMAX_DATA_DIR`, `TALLY_MCODE_DIR` |
| Mistral Vibe | `~/.vibe/logs/session/*/meta.json` | `VIBE_HOME`, `TALLY_VIBE_DIRS` |
| Mux | `~/.xum/sessions/*/chat*.jsonl`, `~/.mux/sessions/*/chat*.jsonl` | `XUM_ROOT`, `MUX_ROOT`, `TALLY_MUX_DIR` |
| OMP | `~/.omp/agent/sessions/**/*.jsonl` | `OMP_CODING_AGENT_SESSION_DIR`, `OMP_CODING_AGENT_DIR`, `TALLY_OMP_DIR` |
| Open WebUI | `<data dir>/webui.db` | `DATA_DIR`, `TALLY_OPENWEBUI_DIR` |
| OpenClaw | `~/.openclaw/agents/*/sessions/*.jsonl` | `OPENCLAW_STATE_DIR`, `OPENCLAW_HOME`, `TALLY_OPENCLAW_DIRS` |
| OpenCode | `$XDG_DATA_HOME/opencode/opencode.db` / `storage/message/` | `OPENCODE_DATA_DIR`, `OPENCODE_DB`, `TALLY_OPENCODE_DB` |
| Pi | `~/.pi/agent/sessions/**/*.jsonl` | `PI_CODING_AGENT_SESSION_DIR`, `PI_CODING_AGENT_DIR`, `TALLY_PI_DIR` |
| Qoder / Qoder CN | `~/.qoder/projects/*/*.jsonl`, `~/.qoder-cn/projects/*/*.jsonl` | `QODER_CONFIG_DIR`, `QODERCN_CONFIG_DIR`, `TALLY_QODER_DIR`, `TALLY_QODERCN_DIR` |
| Qwen Code | `~/.qwen/usage/token-usage-*.jsonl`, `~/.qwen/projects/*/chats/*.jsonl`, `~/.qwen/tmp` | `QWEN_CODE_HOME`, `QWEN_HOME`, `QWEN_RUNTIME_DIR`, `TALLY_QWEN_DIR` |
| Step Code | `~/.stepcode/agent/sessions/**/*.jsonl` | `STEP_CODING_AGENT_SESSION_DIR`, `STEP_CODING_AGENT_DIR`, `TALLY_STEP_DIR` |
| ZCode | `~/.zcode/cli/db/db.sqlite` | `ZCODE_DATA_BASE_DIR`, `ZCODE_STORAGE_DIR`, `TALLY_ZCODE_DIR` |
| Zed | `<data dir>/Zed/threads/threads.db` | `TALLY_ZED_DIR` |

</details>

Something missing? [Adding a tool](./CONTRIBUTING.md#adding-a-tool) takes one file.

## Credits

Tally is built on [TokenView](https://github.com/Fei2411/TokenView), which found out how to read most of these logs. See [NOTICE](./NOTICE). [Apache License 2.0](./LICENSE).
