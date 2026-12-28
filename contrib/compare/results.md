# Local token counts on 28 December 2026

Tally at `08179f3` matched 21 of 30 cases. Reader `83dcd7a` matched 29,
counting the parent response twice when the child file came first.
After the child-first fix, `815fead` matched all 30. The other columns
gave the same results on both 30-case runs.

## Tally cases that changed

| Codex case | Expected | Original `08179f3` | Reader `83dcd7a` |
|---|---:|---:|---:|
| cache-write | 12 | 16 | right |
| child-first | 17 | 29 | 29 |
| compaction | 12 | 0 | right |
| fork-copy | 12 | 24 | right |
| ledger-prefix | 12 | 0 | right |
| restarted-higher | 31 | 19 | right |
| restarted-small-drop | 23 | 12 | right |
| restarted-total | 17 | 12 | right |
| window-full | 17 | 12 | right |

## All cases at `815fead`

A number is the observed total when it differs from Expected. **right** means
an exact match. A dash means the adapter was not used for that family.
**no result** means toktrack exited with “No usage data found from any CLI”
and supplied no numeric total. A zero means a numeric zero or a successful
report with an empty collection. Some totals are computed from reported
components. [Method, limits and reproduction](README.md) · [Inputs and calculations](cases/)

| Case | Expected | Tally | ccusage | Tokscale | Splitrail | toktrack | CodexBar | CodeBurn | AgentsView | T3 parser | TokenView | claude-usage | Monitor | token-tracker |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| claude-cache-read | 4108 | right | right | right | right | right | right | right | right | right | right | right | right | right |
| claude-mixed-ttl | 6156 | right | right | right | right | right | right | right | right | right | right | right | right | right |
| claude-ordinary | 12 | right | right | right | right | right | right | right | right | right | right | right | right | right |
| claude-read-write | 6156 | right | right | right | right | right | right | right | right | right | right | right | right | right |
| claude-search | 12 | right | right | right | right | right | right | right | right | right | right | right | right | right |
| claude-stream | 15 | right | right | right | right | right | right | right | right | right | right | right | right | right |
| claude-stream-growing | 15 | right | right | right | right | right | right | right | right | right | right | right | right | 12 |
| claude-subagent | 19 | right | right | right | right | right | right | right | right | right | right | right | right | right |
| claude-two-requests | 24 | right | right | right | right | right | right | right | right | right | right | right | right | right |
| codex-archive | 12 | right | right | right | right | right | right | right | right | right | right | 0 | — | 0 |
| codex-cache-reasoning | 12 | right | right | right | right | right | right | right | right | right | right | right | — | right |
| codex-cache-write | 12 | right | right | right | right | right | right | right | right | right | 16 | right | — | right |
| codex-child-first | 17 | right | right | right | 29 | right | right | right | right | right | 29 | right | — | right |
| codex-compaction | 12 | right | right | 0 | 0 | no result | right | right | right | right | 0 | right | — | 0 |
| codex-equal-requests | 24 | right | right | right | right | right | right | right | right | right | right | right | — | right |
| codex-fork-copy | 12 | right | right | right | 24 | right | right | right | right | right | 24 | 24 | — | 24 |
| codex-ledger-and-snapshot | 12 | right | right | right | right | right | right | right | right | right | right | right | — | right |
| codex-ledger-prefix | 12 | right | 0 | 0 | 0 | no result | right | right | right | right | 0 | right | — | 0 |
| codex-ordinary | 12 | right | right | right | right | right | right | right | right | right | right | right | — | right |
| codex-rate-update | 12 | right | right | right | right | right | right | right | right | right | right | right | — | right |
| codex-restarted-higher | 31 | right | right | right | right | right | 19 | right | right | right | 19 | 12 | — | 19 |
| codex-restarted-small-drop | 23 | right | right | 12 | right | right | 12 | right | right | right | 12 | 12 | — | 11 |
| codex-restarted-total | 17 | right | right | 12 | right | right | 12 | right | right | right | 12 | 12 | — | 5 |
| codex-two-requests | 17 | right | right | right | right | right | right | right | right | right | right | right | — | right |
| codex-window-full | 17 | right | right | 12 | right | right | right | right | right | right | 12 | right | — | 5 |
| gemini-legacy-tools | 10640 | right | right | right | 10140 | 10140 | — | 10140 | 18140 | — | right | — | — | — |
| gemini-ordinary | 12 | right | right | right | right | right | — | right | right | — | right | — | — | — |
| gemini-thinking | 16 | right | right | right | right | right | — | right | 19 | — | right | — | — | — |
| gemini-two-answers | 24 | right | right | right | right | right | — | right | 14 | — | right | — | — | — |
| gemini-update | 12 | right | right | right | right | right | — | right | right | — | right | — | — | — |

## Antigravity follow-up on 29 December 2026

The additional [usage case](cases/antigravity-usage/expected.json) ran separately
with the same pinned archives and the extended T3 adapter. Values below are token totals from each adapter.

| Expected | Tally | ccusage | Tokscale | Splitrail | toktrack | CodeBurn | AgentsView | T3 parser | TokenView |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 103 | 103 | 103 | 103 | 96 | 103 | 103 | 96 | 103 | 96 |

For this input the transcript alone gives 96. Field 4 in the SQLite usage
message adds 7 written tokens. A total of 96 alone cannot establish how a
tracker classified its components.

## What ran

Apple Silicon macOS, Python 3.15.3, Node 26.15.1. These are the downloaded
archives or wheels, with SHA-256 of their bytes. Build dependencies are
outside the checksums. The local Tally source was read from the checkout.
Its `git archive 815fead tally config.json prices.json subscriptions.json hub.json`
had SHA-256 `7901993b49d9c442b6e81803772bca5df5e103186e6b11940f5e3d4d50f2e673`.

| Download | Interface | SHA-256 |
|---|---|---|
| [ccusage 20.1.5](https://registry.npmjs.org/@ccusage/ccusage-darwin-arm64/-/ccusage-darwin-arm64-20.1.5.tgz) | CLI | `c9579883e11bc3f124d0f6078d5ca257ce970c858e72c7d269f78a90965aec27` |
| [Tokscale 4.28.0](https://registry.npmjs.org/@tokscale/cli-darwin-arm64/-/cli-darwin-arm64-4.28.0.tgz) | CLI | `d4fa9ca09c301e09e3b4efc39401ee3e6aa4aad114b7627e76a5ce931bdb8a52` |
| [CodeBurn 0.10.1](https://registry.npmjs.org/codeburn/-/codeburn-0.10.1.tgz) | CLI | `2790731c438da88430bd931ff91cc0599da5858e25458309ec856ead5c78aa12` |
| [Splitrail 3.13.3](https://github.com/Piebald-AI/splitrail/releases/download/v3.13.3/splitrail-v3.13.3-aarch64-apple-darwin.tar.gz) | CLI | `893d4296bc3121ba94635f4b883ce48f946da355227d00795ff819eef4c5add8` |
| [toktrack 2.23.1](https://github.com/mag123c/toktrack/releases/download/v2.23.1/toktrack-darwin-arm64.tar.gz) | CLI | `dbc97a5d434b141eff4c870000b23f0123b9a9e4e62134c7c6f0937fb7713af3` |
| [CodexBar 0.88.3](https://github.com/steipete/CodexBar/releases/download/v0.88.3/CodexBarCLI-v0.88.3-macos-arm64.tar.gz) | CLI | `ef59216ac0d80fe80bc740e5dcd77941000395349cf2f737c02575c9d2349897` |
| [Claude Code Usage Monitor 4.0.2](https://files.pythonhosted.org/packages/99/86/9a9260fa0297379192355a86250b681a10f44938f6f70dd55f8d428b4df3/claude_monitor-4.0.2-py3-none-any.whl) | Python reader | `ddf1700f8aef5ef1f4402808631c61219840ef0bcbebf21854e69037fdf64f3b` |
| [token-tracker 0.5.9](https://files.pythonhosted.org/packages/c1/cd/d3df97e15677d483b14732d27e794fac769daa56a7f6907c42bedb6da071/token_tracker-0.5.9-py3-none-any.whl) | Python reader | `904f109767f3abbae6f5ea884edab9b580e5698b3a0158e0ec19acc4858264dd` |
| [TokenView 2.1.0 · 943036e](https://codeload.github.com/Fei2411/TokenView/tar.gz/943036e3bc4d41215717bedcaa0ce5b020c240cd) | Python reader | `13cd85a4ab890448c4d155e05c83904a6ab901fd782c432117d482234136e4cd` |
| [claude-usage 1.7.1 · 3190288](https://codeload.github.com/phuryn/claude-usage/tar.gz/3190288dd24c3b10febde6010e2232d8cc50dbeb) | Python reader | `a8162ccc1c37824d6a7e2ea65402664ac85e3a7ecc1fc88ad62ce74e0b097761` |
| [AgentsView 0.53.0](https://github.com/kenn-io/agentsview/releases/download/v0.53.0/agentsview_0.53.0_darwin_arm64.tar.gz) | CLI | `26973f81c469094c9e9f3a436053c78751192c098e30b7523da0436f008b9d06` |
| [T3 Code 9469342](https://codeload.github.com/pingdotgg/t3code/tar.gz/9469342df36acb995f6ba1b91d1a6ccb9c8fe4c4) | Bundled parsers | `ffef11c4f08836c4c5ae6a698e03378b4dad41e79f8423077251d9599ecaae1e` |
