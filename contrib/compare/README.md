# Counting the same invented logs

Run `python3 contrib/compare/run.py --tally-only` from a checkout with Python 3.10+.
For the comparison, run `python3 contrib/compare/run.py` on macOS with the optional
tools below. Missing tools are skipped. The runner never installs anything.
[Recorded results and artifact checksums](results.md) apply to one run only.
The runner uses the tools you supply, so verify the versions before comparing runs.

Each case has a miniature home directory and an expected token total with its
calculation and sources. Logs retain the fields needed to identify and count
requests. They omit unrelated conversation and environment metadata. The example
numbers are invented, including cache sizes. No prompt was sent to a provider.

The unit is tokens across the whole fixture, including cache reads and writes,
with reasoning counted once. A match says nothing about the price, date bucket,
account, model attribution or number of requests. For example, two wrong bucket
counts can cancel. Each tracker starts cold, with an empty database and no prior
sessions. This does not test a live dashboard, incremental updates or recovery
after deletion.

## Run optional tools

Use a temporary directory outside your account home for tools, caches and the
Python environment. Each tracker runs serially under `nice -n 10`. On macOS,
`sandbox-exec` denies network access, reading the account home and writes outside
the temporary home (except /dev/null). The worker script and Tally's own checkout
are readable as needed. Other platforms run only the local Tally readers.
The script uses UTC. CodeBurn's explicit date window covers the fixture dates
because its "all" preset uses a moving window.

* Extract the pinned arm64 archives for ccusage, Tokscale, Splitrail, toktrack,
  CodexBar and AgentsView. Put their executable directories on PATH. Keep the
  companion files with each executable. For CodeBurn, use
  `npm install --prefix "$D/node" --ignore-scripts --no-audit --no-fund codeburn@0.10.1`
  and add `$D/node/node_modules/.bin` to PATH. Set D to the temporary directory.
* Use `uv venv "$D/venv"` and
  `uv pip install --python "$D/venv/bin/python" --only-binary :all: claude-monitor==4.0.2 token-tracker==0.5.9`.
  Run the comparison with that Python. Extract the TokenView and claude-usage
  source archives and export TOKENVIEW_SRC and CLAUDE_USAGE_SRC pointing to
  their respective source roots. These adapters use the actual Python readers.
  Tally and TokenView sum the four token columns in events, claude-usage sums
  turns, Monitor uses load_usage_entries and token-tracker uses load_entries.
* AgentsView syncs its local archive with the daemon disabled before each
  offline report. The CLI adapters use published JSON totals when available
  and otherwise sum reported components. See the command and field list in
  [run.py](run.py). Tokscale separates reasoning from visible output. Splitrail
  includes reasoning in Codex output and reports Gemini thoughts separately.
* T3 uses the Claude and Codex parsers with mergeUsageCopies, and its
  Antigravity SQLite reader. It has no server or account context here.
  To reproduce, set T3 to the extracted T3 source root and run the following with Node 26, npm and a POSIX shell.

```sh
npm install --prefix "$D/t3deps" --ignore-scripts --no-audit --no-fund \
  effect@4.2.0 @effect/platform-node@4.2.0 esbuild@0.28.2
(
  cd "$T3" || exit 1
  ln -s "$D/t3deps/node_modules" node_modules
  mkdir -p node_modules/@t3tools
  for d in packages/*; do ln -s "$PWD/$d" "node_modules/@t3tools/${d##*/}"; done
  cat > reader.ts <<'TS'
import {readAntigravityUsage} from './apps/server/src/provider/Drivers/antigravityUsageReader.ts'
import * as Effect from 'effect/Effect'
import * as NodeFileSystem from '@effect/platform-node/NodeFileSystem'
import * as NodePath from '@effect/platform-node/NodePath'
if (process.argv[2] === 'antigravity') {
 const r=await Effect.runPromise(readAntigravityUsage(process.argv[3],0).pipe(
   Effect.provide(NodeFileSystem.layer),Effect.provide(NodePath.layer)))
 if (r.errors.length) throw new Error('Antigravity read failed')
 console.log(JSON.stringify(r.files.flatMap(f=>f.records.map(r=>r.totals))))
 process.exit(0)
}
import {parseClaudeLine} from './apps/server/src/provider/Drivers/claudeUsage.ts'
import {parseCodexLine,initialCodexScanState} from './apps/server/src/provider/Drivers/codexUsage.ts'
import {mergeUsageCopies} from './apps/server/src/usage/usageAggregation.ts'
import {readFileSync} from 'node:fs'
const rows = new Map()
for (const file of process.argv.slice(2)) {
 const state=initialCodexScanState()
 for(const line of readFileSync(file,'utf8').trim().split('\n')){
  for(const r of file.includes('.claude/')?parseClaudeLine(line):parseCodexLine(line,state)){
   const k=r.dedupeKey??Symbol()
   rows.set(k,rows.has(k)?mergeUsageCopies(rows.get(k),r):r)
  }
 }
}
console.log(JSON.stringify(Array.from(rows.values()).map(r=>r.totals)))
TS
  node_modules/.bin/esbuild reader.ts --bundle --platform=node --format=esm --outfile="$D/reader.mjs"
)
export T3_READER="$D/reader.mjs"
```

## Codex restarts and forks

The three restarted-total cases model **Codex 0.55.0**. On resume the recorder
[appended to the existing file](https://github.com/openai/codex/blob/2e2063cab1cae3d57ffd439c3c232b766de60c1f/codex-rs/core/src/rollout/recorder.rs#L154-L161).
[New history started with no token information](https://github.com/openai/codex/blob/2e2063cab1cae3d57ffd439c3c232b766de60c1f/codex-rs/core/src/conversation_history.rs#L27-L32).
[Replay rebuilt messages and compactions](https://github.com/openai/codex/blob/2e2063cab1cae3d57ffd439c3c232b766de60c1f/codex-rs/core/src/codex.rs#L943-L968)
and skipped token events. The [first usage after resume](https://github.com/openai/codex/blob/2e2063cab1cae3d57ffd439c3c232b766de60c1f/codex-rs/protocol/src/protocol.rs#L715-L742)
therefore started a fresh total. The first request used 12 tokens and the
next used 5, 11 or 19. Even 19 is a restart here. The second snapshot says
all 19 were used in the last request. There is no invented reset event.

The newer [resume path restores the last snapshot](https://github.com/openai/codex/blob/8eb11e410dab255ba2cb9ab4545b73e4805a3e1a/codex-rs/core/src/session/mod.rs#L2136-L2143).
The separate window-full case uses its [context overflow handling](https://github.com/openai/codex/blob/8eb11e410dab255ba2cb9ab4545b73e4805a3e1a/codex-rs/protocol/src/protocol.rs#L2737-L2753).
That marker sets a capacity value and clears the individual counters. The
response records supply independent evidence of actual usage. These examples
do not identify the cause or frequency of resets in anyone's private history.

In the child-first case the filenames use different local offsets, while the
JSON timestamps remain UTC. Sorting by filename visits the child first. Each
tracker chooses its own scan order. The copied request retains the parent's
thread and response IDs. A second, distinct response belongs to the child.
The expected total is independent of scan order.

## Antigravity

The first-party Go binaries contain serialized `google.protobuf.FileDescriptorProto`
messages. These byte ranges use zero-based file offsets, in bytes. For example,
read the indicated slice of your matching build and pipe it to
`protoc --decode=google.protobuf.FileDescriptorProto google/protobuf/descriptor.proto`.
No app or server needs to run.

| Binary and SHA-256 | codeium_common.proto offset + size | cortex.proto offset + size |
|---|---:|---:|
| Antigravity 2.43.1, Contents/Resources/bin/language_server · `fe6d2adcf92165d09ac06f29d162daf8e2155f562f061e4b79e10e82d5aa0669` | 77468249 + 191727 | 77659976 + 233253 |
| agy 1.6.4 · `13582618a5470511c1fdecfb77f725757076785defb807e6803a06413e43f926` | 96604474 + 191914 | 97029636 + 234405 |

The app version is CFBundleShortVersionString. The CLI version string starts
at byte 263641018 and agrees with the CLI server startup version.
Both builds give the following mapping. Names below are in `exa.cortex_pb`
except for `ModelUsageStats` and `Model` in `exa.codeium_common_pb`.

| Message | Field numbers and names |
|---|---|
| `CortexStepGeneratorMetadata` (gen_metadata.data) | 1 chat_model, 2 step_indices, 4 execution_id, 5 error |
| `ChatModelMetadata` | 3 model, 4 usage, 9 chat_start_metadata (ChatStartMetadata.4 created_at), 11 time_to_first_token, 12 streaming_duration, 14 retries, 17 retry_infos, 19 response_model, 20 custom_metadata, 21 model_display_name, 22 response_model_full |
| `CortexStepMetadata` (steps.metadata) | 1 created_at, 8 completed_at, 9 model_usage, 20 source_trajectory_step_info, 23 tool_call_output_tokens, 24 model_info, 28 retry_infos |
| `CortexStepType` / `CortexStepStatus` | 15 PLANNER_RESPONSE, 23 CHECKPOINT / 3 DONE, 5 CLEARED, 6 CANCELED, 7 ERROR |
| `SourceTrajectoryStepInfo` | 1 trajectory_id, 2 step_index, 3 metadata_index, 4 cascade_id |
| `RetryInfo` | 2 usage, 3 error, 4 trace_id, 5 retry_reason, 6 consumed_credits, 7 wait_time |
| `ModelUsageStats` | 1 model, 2 input_tokens, 3 output_tokens, 4 cache_write_tokens, 5 cache_read_tokens, 7 message_id, 9 thinking_output_tokens, 10 response_output_tokens, 11 response_id, 12 provider_assigned_message_id, 17 tool_use_prompt_tokens_details |
| `Model` | 1535 MODEL_PLACEHOLDER_M535. The response model and display name on observed generations identify Gemini 4 Neon (XHigh). The enum alone does not promise a permanent mapping. |

The Go reflection records for `chatconverters.stepSummary` start at file
offset 183477040 in the server and 261315024 in agy. Both name the JSON fields
`step_index`, `created_at`, `model`, `input_tokens`, `cache_read_tokens` and
`output_tokens`. Only this agy build also names `response_id`. Neither summary
has a cache-write counter. Thinking text and tool calls supply no extra counts.

In paired records cache reads can exceed input, and output equals thinking
plus response. The fixture includes a synthetic cache write to exercise field
4. Its existence in the descriptor proves the field's meaning, not that a
particular backend emits it. The planner response, step, retry and transcript
are four views of one call. No bill or monetary charge is inferred.

For a separate macOS check on your own logs, run
`nice -n 10 python3 contrib/compare/check_antigravity.py`. It backs up the
local Tally database with SQLite, runs only this reader twice on the copy
and prints UTC+10 monthly totals, scan times and memory. The live logs can
change between runs. No sync is performed.

## Scope decisions
* No reset without a documented writer, last-only or total-only snapshot,
  reversed stream, ambiguous request identity, synthetic nonzero usage, or
  speculative fork timing. The copied fork is written in one burst. The
  ledger-prefix case explicitly tests a partial file after a persisted response.
* The Claude stream examples use Anthropic's cumulative usage rule. A linked
  issue documents the transcript shape as an observation, not an API guarantee.
* Excluded price-only, retention, timezone, interrupted-write and multi-machine
  tests need a different measurement. Other providers were outside the four
  requested families.
* CC Switch and Token Monitor were not run (desktop apps). better-ccflare was
  not run (proxy). No verdict for those tools or for unsupported adapters.
