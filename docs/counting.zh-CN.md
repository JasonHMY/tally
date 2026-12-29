# Tally 怎么算

Tally 展示的每一个数字，都来自你电脑本地的日志和数据库，再按 [`prices.json`](../prices.json) 里的公开价表折算。这一页把每一条计算规则写清楚，方便你随时拿原始日志和官方账单来核对。

## 1. 一个数字代表什么

### Token 用量

每一次模型调用，Tally 都会分别存下四项 token，再加成一个总数：

```
tokens = 输入（未命中缓存）+ 读缓存 + 写缓存 + 输出
```

- **输入（input）**：只算没有命中缓存的新输入 token。
- **读缓存（cache_read）**：从服务商提示词缓存里读出的输入 token。
- **写缓存（cache_write）**：写入缓存的输入 token。如果日志把 1 小时写缓存单独拆了出来（`cache_write_1h`），它属于 `cache_write` 的一部分，只用来按更高单价计费，不会重复相加。
- **输出（output）**：模型生成的 token。

### 思考 token 算在哪

思考（reasoning / thinking）token 统一算在**输出**里。各家工具和接口写法不同，Tally 按来源分别处理：

- OpenAI（Codex）、Anthropic（Claude Code）和 Grok 已经把思考 token 算进了 `output_tokens`，Tally 原样保留。
- Gemini CLI（`thoughts`）、OpenCode、Kilo CLI、MiCode 等把思考 token 单独写在 `output` 旁边的工具，Tally 会把它们加进 `output` 一次。
- Hermes 的 `reasoning_tokens` 是 `output_tokens` 里的一部分，Tally 不再加一遍。

### 为什么读缓存占了大头

写代码时，每一轮对话都要把系统提示词、工具定义和历史消息重新发给模型。其中绝大部分都会命中缓存。因此读缓存往往占到总 token 的大多数，不过每百万 token 的单价通常只有普通输入的 2.5% 到 10%。

### 折算金额

金额按每一次调用的用量乘以 [`prices.json`](../prices.json) 里的官方 API 刊例价得出。

- **工具自己报的账单价优先。** 如果工具在日志里记录了可信的服务商美元实付金额（例如 Cursor 和 GrokBot 的账号同步记录、OpenCode、Junie、Cherry Studio 由服务商返回的美元费用），Tally 直接采用这个数，不再用价表重算。
- **Kilo CLI 的 `cost` 可能带着子代理的费用。** 从 v7.2.26 起，它把子代理的花费加到启动子代理的那条回复上（token 不加），而子代理自己的回复我们也在算。所以每次读库时，Tally 从那条回复里减掉子代理当时已经入账的费用，并且不低于回复自己各步费用之和。还没入账的部分留在父回复上，因此不管哪个先出现，合计都等于 Kilo 记的数。有步骤没写费用的回复保持它写的 `cost`。OpenCode 和 MiCode 不做这种相加。
- **订阅套餐实际并不是按这个数扣费。** 如果你用的是 Claude Pro / Max、ChatGPT Plus / Pro、Cursor Pro 这类包月套餐，账单上扣的是月费。页面上的折算金额代表同样的 token 按公开 API 价格要花多少钱。
- **Hermes。** `actual_cost_usd` 大于 0，或者等于 0 且 `cost_status` 是 `actual` 时用它；否则仍用 Hermes 的估价。其他状态下的 0 是套餐包掉了，不代表这次调用免费。Hermes 自己的总额（先实付，没有用估价，再没有算 0）回答的是另一个问题：实际付了多少。

## 2. 一次调用只算一次

编程工具会反复重写会话文件、流式写入多条片段、把历史复制到分支里，或者由两个工具先后记录同一轮调用。Tally 按下面这些规则去重，保证一次模型调用只算一次。

### Claude 流式写入的多条副本

Claude Code 会为同一次回答的每一个内容块各写一行 JSONL。这些行共用同一个 `message.id`，其中 `output_tokens` 会逐块增长。Tally 以 `claude:<message.id>` 为唯一标识（没有时依次退回 `requestId` 和 `uuid`），只保留用量最全的那一份。

```json
{"type":"assistant","timestamp":"2026-12-20T10:00:01Z","sessionId":"s1","message":{"id":"msg_1","model":"claude-sonnet-4-6","usage":{"input_tokens":10,"cache_read_input_tokens":100,"cache_creation_input_tokens":0,"output_tokens":2}}}
{"type":"assistant","timestamp":"2026-12-20T10:00:03Z","sessionId":"s1","message":{"id":"msg_1","model":"claude-sonnet-4-6","usage":{"input_tokens":10,"cache_read_input_tokens":100,"cache_creation_input_tokens":0,"output_tokens":9}}}
```

正确总数：**119 token**（10 输入 + 100 读缓存 + 9 输出），只算一次。回答内部 `usage.iterations` 里额外触发的服务端调用（`advisor_message` 和 `compaction`）会用 `claude:<id>:<index>` 单独建键，各自算一次。

### 续接、分支与子代理副本

在 Claude Code 里续接或分叉会话，会把旧对话的回答行复制到新文件，带上 `forkedFrom` 标记，同时没有原来的 `api-request` 行。Tally 沿用同一个 `claude:<message.id>`，保证全局只算一次。归属哪个会话、记在哪个时间，看证据强弱：同文件里带 `api-request` 的原行优先于无标记行，无标记行优先于带 `forkedFrom` 的复制行；证据相同时取最早的时间戳。`subagents/` 下的子代理文件各自有独立的消息 ID，分别计入一次。

```json
{"type":"api-request","id":"req_1","timestamp":"2026-12-20T10:00:00Z"}
{"type":"assistant","requestRef":"req_1","timestamp":"2026-12-20T10:00:02Z","sessionId":"parent","message":{"id":"msg_2","model":"claude-sonnet-4-6","usage":{"input_tokens":10,"output_tokens":5}}}
{"type":"assistant","timestamp":"2026-12-20T10:05:00Z","sessionId":"child","forkedFrom":{"sessionId":"parent"},"message":{"id":"msg_2","model":"claude-sonnet-4-6","usage":{"input_tokens":10,"output_tokens":5}}}
```

正确总数：**15 token**，归属 `parent` 会话，时间记在 `10:00:02Z`。Pi、OMP 和 OpenClaw 的读取器也会在分叉文件里跳过其他会话已经记过的同条目 ID、同时间、同用量的复制行。

### Codex 累计总数与重复推送

Codex 的 `token_count` 事件同时带有会话累计值 `total_token_usage` 和单次用量 `last_token_usage`。额度刷新经常会重复写下相同的 `total_token_usage`，期间并没有新的模型调用。只要 `total_token_usage` 和文件里上一条完全一致，Tally 就会跳过。

```json
{"timestamp":"2026-12-20T10:00:01Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2},"last_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2}}}}
{"timestamp":"2026-12-20T10:00:02Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2},"last_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2}}}}
```

正确总数：**12 token**（重复快照跳过）。

### Codex 累计值归零重启

在很长的线程或旧版 Codex 续接时，`total_token_usage` 会在文件中途从零重新开始。如果只取历史最高值，重启后的调用就会漏算，直到重新超过旧峰值。有 `last_token_usage` 时，Tally 直接读单次用量；没有 `last_token_usage` 而累计值变小时，按新的 `total_token_usage` 计入。

```json
{"timestamp":"2026-12-20T10:00:01Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2},"last_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2}}}}
{"timestamp":"2026-12-20T10:01:00Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":4,"cached_input_tokens":0,"output_tokens":1},"last_token_usage":{"input_tokens":4,"cached_input_tokens":0,"output_tokens":1}}}}
```

正确总数：**17 token**（12 + 5）。

### Codex 上下文压缩

Codex 压缩线程上下文时，会写入一条 `compacted` 事件，里面带有 `compaction_response_id` 和 `latest_token_usage_record`，但不会推动 `token_count`。Tally 直接读取这条压缩记录，把压缩调用计入一次。

```json
{"timestamp":"2026-12-20T10:02:00Z","type":"compacted","payload":{"compaction_response_id":"resp_c1","latest_token_usage_record":{"response_id":"resp_c1","thread_id":"t1","usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2}}}}
```

正确总数：**12 token**。

### Codex 分叉父会话

分叉出来的 Codex 日志会把父会话的 `session_meta`（`forked_from_id`）和早期记录一起复制过来（记录上的 `thread_id` 仍指向父会话）。Tally 会把父子会话归入同一个家族，无论先扫到父文件还是子文件，家族里已经算过的 `response_id` 或累计总数都会跳过。

```json
{"timestamp":"2026-12-20T10:00:00Z","type":"session_meta","payload":{"id":"child","forked_from_id":"parent"}}
{"timestamp":"2026-12-20T10:00:01Z","type":"token_usage_record","payload":{"response_id":"resp_1","thread_id":"parent","usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2}}}
{"timestamp":"2026-12-20T10:00:02Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2},"last_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2}}}}
{"timestamp":"2026-12-20T10:00:05Z","type":"token_usage_record","payload":{"response_id":"resp_2","thread_id":"child","usage":{"input_tokens":4,"cached_input_tokens":0,"output_tokens":1}}}
{"timestamp":"2026-12-20T10:00:06Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":14,"cached_input_tokens":0,"output_tokens":3},"last_token_usage":{"input_tokens":4,"cached_input_tokens":0,"output_tokens":1}}}}
```

父子两个文件合起来的正确总数：**17 token**（`resp_1` 的 12 只算一次，加上 `resp_2` 的 5）。

### Codex 逐响应账本

新版 Codex 日志每次模型响应都会写一条带 `response_id` 的 `token_usage_record`。同一轮里随后跟来的 `token_count` 只要用量一致，Tally 就会把两者配成一次调用，采用 `token_usage_record` 的响应 ID 和时间戳。如果一轮中途打断、没有写出 `token_count`，未配对的 `token_usage_record` 依然会单独计入一次。

```json
{"timestamp":"2026-12-20T10:00:01Z","type":"token_usage_record","payload":{"response_id":"resp_9","thread_id":"t1","usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2}}}
{"timestamp":"2026-12-20T10:00:02Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2},"last_token_usage":{"input_tokens":10,"cached_input_tokens":0,"output_tokens":2}}}}
```

正确总数：**12 token**（配成 `10:00:01Z` 的一次调用）。

### Gemini 整文件重写

Gemini CLI 每一轮都会重写整个 `.json` 会话文件（或在 `.jsonl` 里追加 `$set` 快照），把之前的消息连同原来的消息 ID 再写一遍。Tally 用 `gemini_cli:<sessionId>:<msg.id>` 标识每一条回答，文件重写时不会重复累加旧消息。

```json
{"sessionId":"g1","messages":[{"id":"m1","type":"gemini","timestamp":"2026-12-20T10:00:01Z","model":"gemini-2.5-pro","tokens":{"input":10,"cached":0,"output":2,"thoughts":0,"tool":0,"total":12}}]}
{"sessionId":"g1","messages":[{"id":"m1","type":"gemini","timestamp":"2026-12-20T10:00:01Z","model":"gemini-2.5-pro","tokens":{"input":10,"cached":0,"output":2,"thoughts":0,"tool":0,"total":12}},{"id":"m2","type":"gemini","timestamp":"2026-12-20T10:01:00Z","model":"gemini-2.5-pro","tokens":{"input":8,"cached":4,"output":4,"thoughts":0,"tool":0,"total":12}}]}
```

正确总数：**24 token**（`m1` 计 12，`m2` 计 12）。

### 缓存是包在输入里还是写在旁边

Anthropic 日志里的 `input_tokens` 不含缓存读写；OpenAI 和 Gemini 日志里的 `input_tokens` 已经把缓存读包含在内（新版 Codex 还把 `cache_write_input_tokens` 也算进了 `input_tokens`）。遇到包含式写法时，Tally 会先从输入里减去缓存部分，确保缓存 token 只出现在 `cache_read` 或 `cache_write` 里，不会算两遍。

```json
{"provider":"anthropic","usage":{"input_tokens":10,"cache_read_input_tokens":100,"cache_creation_input_tokens":20,"output_tokens":5}}
{"provider":"openai","usage":{"input_tokens":130,"cached_input_tokens":100,"cache_write_input_tokens":20,"output_tokens":5}}
```

这两次调用的正确总数都是：**135 token**（10 未命中缓存输入 + 100 读缓存 + 20 写缓存 + 5 输出）。

Goose 写的输入包含读写缓存两部分，总数则是输入加输出。只有总数正好这么写、缓存又放得进输入时，Tally 才按这个读法扣掉缓存。没有总数、总数不是数字、或者总数把缓存另外算了一遍时，输入照原样保留，所以很老的会话可能把缓存算两遍。

### 同一次调用被两个工具看到

有些工具会调用或导入其他工具的日志：

- **DS Bot** 会在临时目录里启动 Claude Code、Codex、Gemini CLI、OpenCode 等子代理，并把用量记进自己的 `usage.sqlite`。其他读取器都会跳过 DS Bot 的临时目录（Codex 还会跳过 `originator: "ds-bot"`），让这些调用只在 DS Bot 里算一次。
- **Cherry Studio** 会同时在 `cherrystudio.sqlite` 和 `.claude/projects/*.jsonl` 里记录 Claude 代理的调用。Tally 跳过 SQLite 里 `claude-agent:` 开头的行，给 JSONL 里的行使用和 Claude 读取器相同的 `claude:<message.id>`，并排在 Claude 读取器之后执行，两边都看到的调用只算一次。
- **Qoder 和 Qoder CN** 会在 `sessionMigration.sqlite` 里记录从其他工具导入的会话。Tally 会跳过早于 `imported_at` 的调用。
- **Claude 桌面端**会在 `.claude/projects/` 旁边写一份重复的 `audit.jsonl`。Tally 不读 `audit.jsonl`。

```json
{"source":"cherrystudio_sqlite","request_id":"claude-agent:req_1","input_tokens":100,"output_tokens":20}
{"source":"claude_jsonl","type":"assistant","sessionId":"s1","timestamp":"2026-12-20T10:00:01Z","message":{"id":"msg_5","model":"claude-sonnet-4-6","usage":{"input_tokens":100,"output_tokens":20}}}
```

正确总数：**120 token**（SQLite 里的重复行跳过，`claude:msg_5` 只算一次）。

### Antigravity

Antigravity 会把文本日志和会话数据库合并在一起，用请求 ID 和原始步骤区分每一次调用，并汇总输入、读缓存、写缓存和输出；思考 token 已经包含在输出里。记录了用量的失败调用和上下文压缩也会计入，不做任何估算。字段含义已对照厂商自己的程序核实。已知限制：不读旧版 `.pb` 归档，且目前尚未见到非零写缓存的样本。

### 其他读取器的规则与限制

- **Factory Droid 和 Mistral Vibe**：单次调用之和不少于会话总数（`settings.json` 或 `meta.json`）时逐次计入；对不上或缺失时，整段会话按总数记为一行，放在会话创建当天。
- **Pi 家族（Pi、OMP、Step Code）**：日志被重写变短时，不会撤回已经算过的调用；只有日志把同一次调用换成了新 ID 时，才会收回旧记录。
- **Auggie**：一轮对话里出现多条 `token_usage` 时，取最后一条有数字的记录。厂商代码本身对这些记录是各自独立还是后者覆盖前者写得并不明确。
- **Copilot CLI**：既没有 `id` 也没有 `interactionId` 的调用以行号作为标识，如果文件重写导致行号移动，会被再算一次。
- **OpenClaw 重置和删除的会话**：除了 `<session>.jsonl`，Tally 还读 `<session>.jsonl.reset.<时间>` 和 `<session>.jsonl.deleted.<时间>`（普通文本或 `.zst`），也就是 OpenClaw 自己计用量的那些文件。它们排在还在用的记录之后读：只补没人算过的调用，不撤回任何记录，会话名和项目路径只在空着时填。普通文本归档按完整的行计；压缩归档要能整个解开才计。运行轨迹（`.trajectory`）和压缩检查点不算用量。2.4.2 及以前版本从它们里面数出来的记录（会话名带这两种后缀），升级时撤回一次。
- **压缩日志（`.zst`）**需要 Python 3.14 以上、`zstandard` 包或 `zstd` 命令。三者都没有时读不到；Codex、OpenClaw 和 DeepSeek Harness 都一样。

### 写坏的记录

DS Bot、Codex、Claude Code、Cursor、Amp、Factory Droid、OpenClaw、Mistral Vibe、Goose、Hermes 和 Devin 遇到这样的记录时只丢这一条：数字是任何计数器都写不出的（文字、负数、小数、超过一万亿），时间不可能是某次调用的时间，该写对象的地方写了别的东西，或者该写会话、调用、型号的名字或编号的地方放了对象或列表。读不成 JSON、或嵌套太深读不动的行直接跳过。文件里其他记录照常计，采集日志只写跳过了几条，不写内容。这个数是「这次读到的」：同一个文件重读会再说一次，不是总数。Claude Code 一次回答里的每个附加调用单独处理。坏的只是那一处，所以记录里写的型号、项目路径照样沿用。只用来判断其他数字怎么读的总数（Goose、Amp、OpenClaw）坏了时，当作没写。其他任何错误都让这个工具这一轮失败：还没提交的部分撤回，下次接着读补全。Claude Code 和 Codex 每读 100 个文件提交一次，第一次读很多日志时中途断掉不用从头来；已提交的文件都是完整读过的。

时间和型号写成空值不算写坏。日志里时间写成 `[]`、`{}`、`"n/a"` 时当没写时间，改用读取器手上的下一个时间，最后是文件自己的时间；数据库和缓存（Cursor、DS Bot、Goose、Hermes、Devin）里因此没有时间的调用会跳过并记数。型号写成 `{}` 当没写型号（Claude Code 没有型号的行本来就不算一次调用）。

别的工具数据库里不是 UTF-8 的文字，用替换字符读进来。

Codex 的单次用量坏了时，用累计总数的差值算。累计总数或该行时间读不出时跳过这一行，下一次的累计数会把它包进去；已经按逐响应记录算过的调用从差值里扣掉。如果下一行自带单次用量，丢掉的那次调用又没有逐响应记录，就补不回来了。

### 不留日志的无界面运行

脚本用 `--ephemeral` 启动 Codex、或用 `--no-session-persistence` 启动 Claude Code 时，两者都不留日志。你有这样的脚本时，Tally 也能把它们算进来；没有就不用管这一节。只要脚本为这次运行往 `~/.agents/ledger/dispatch-<任意名字>.jsonl` 追加一行，Tally 就会计数。只给不留日志的运行写行，否则会算两次。

```json
{"ts":"2026-12-29T10:00:00+08:00","model":"claude-sonnet-5-6","input_tokens":10,"cache_read_tokens":100,"cache_write_tokens":20,"output_tokens":5,"cost_usd":0.0004}
{"ts":"2026-12-29T10:05:00+08:00","provider":"codex","model":"gpt-6.2-sol","input_tokens":130,"cache_read_tokens":100,"cache_write_tokens":20,"output_tokens":5}
```

两行的正确总数各是 **135 token**。

- `ts` 是运行开始的时间。不带时区偏移时，按读取它的那台电脑的本地时间算。
- `provider` 写 `codex`；Claude Code 写 `claude`、`anthropic` 或不写。其他来源的行不读。
- Codex 的两项缓存包在 `input_tokens` 里，Claude Code 的写在旁边：照工具报的原样写。
- `cost_usd` 是 Claude Code 报的本次费用（包月套餐下并不是实付金额）。带 `"estimated": true` 时不取。Codex 的费用一律不取，按价格表折算。
- 没有 token 的行，只有带非估算的 Claude 费用时才计数。
- 行里的其他内容既不保存也不发送。
- id 由整行文字算出：同一行出现在两份文件里只算一次；读过的行再被改动，会重复计一次。

每次运行记成一行「整个会话」：算一次调用，不按长上下文阶梯价计。这样的一行**无法得知**：单次调用明细、缓存写入保留多久（按 5 分钟价）、是否用了 fast 模式、耗时和项目。脚本在写行之前中断，这次运行就漏掉了。`opus`、`sonnet`、`haiku` 只在 2026 年 11 月的行里认作对应的 5.5 模型；之后的保留原短名，查不到价格，所以请写完整模型名。

### 同一次调用出现在两台电脑上

多台电脑向同一个 Tally 服务器上报时，每次调用都带着全局 `id`。面对多台机器报来的同一条调用，服务器保留**用量最全的那一份**（总 token 最高），一样全时留给**原先持有它的机器**；只有几台都不是原先的持有者时，才取**时间戳最早**的那一台。所以别的电脑先报来更正过的时间，也不会把这条调用抢走；记在哪个时间，看持有者自己最后一次报来的那一份。其他机器最后一次报来的副本存在 `held` 表里。某台机器上的日志后来消失了，已经算过的数字仍会保留；如果机器明确撤回一条记录，服务器会自动改用 `held` 表里的副本顶上。按账号同步的来源（`cursor` 和 `grokbot`）会统一归到 `account`，不归某一台电脑。

```json
{"device":"laptop","event":{"id":"claude:msg_7","input":10,"cache_read":100,"cache_write":0,"output":5}}
{"device":"desktop","event":{"id":"claude:msg_7","input":10,"cache_read":100,"cache_write":0,"output":9}}
```

服务器上的正确总数：**119 token**（取用量最全的一份，只算一次）。Codex 有一处已知边界：由于旧版 Codex 事件 ID 包含 rollout 文件名，如果两台电脑用不同的文件名存了同一段 Codex 历史的重叠副本，服务器会把两边都算进去。

## 3. 时间怎么归属

### 按调用发生的时间，不按文件时间

每一次调用都记在日志里记录的调用时间戳上，只有当日志本身没有时间戳时才退回文件的修改时间。

- **Claude Code**：取胜出副本最早那个内容块的时间戳。
- **Codex**：配对成功时取 `token_usage_record` 的时间戳；只有旧式 `token_count` 时取 `token_count` 的时间戳。
- **例外**：**Zed** 只保存整条线程的累计总数，没有逐次调用的时间，因此整条线程的用量都算在线程创建的那一天（`created_at`）。服务器接收的**按天汇总导入**（daily export）只有日期没有时刻，统一放在服务器时区当天的中午 12 点（当天中午前则放在当前时间）。

### 时区日界与夏令时

按天和按小时分桶都使用你在设置里选定的时区（系统时区、任意 IANA 时区或固定 UTC 偏移）。

- `今天`、`7 天`、`30 天` 和 `自定义` 都以该时区的午夜零点切分。
- `24 小时` 是截至当前整点时钟小时的 24 个真实小时。
- 如果查询区间跨越了夏令时切换，Tally 会通过 Python 的 `zoneinfo` 逐条换算时间戳，不会套用单一固定偏移。
- 春季拨快一小时那天，跳过的那个钟点不会有柱子；秋季拨慢一小时那天，重复出现的钟点会显示两次，第二次带 `+` 后缀。

## 4. 价格

### 来源、核对日期与估算项

[`prices.json`](../prices.json) 收录了 **30 家服务商**的 **231 个模型**以及 **88 个别名**。一条价格要进表，必须同时写明厂商官方定价页链接（`source`）和读取日期（`read`，核对于 **2026-12-28** 和 **2026-12-29**）。表内每一个模型都带有这两项。

其中 **32 个模型**标有 `assumed`，涵盖已退役模型、内部辅助或编排模型，以及厂商自己未列价、只能参考分销商报价的模型。只有一部分价格靠推断时，标在那一次调用上：比如 Qwen 的读缓存，日志分不清是自动缓存还是显式缓存。工具自己报出的服务商实付金额（`reported_cost`）仍优先于价表；按 API 价折算出的金额也不同于你的订阅月费账单。

### 长上下文阶梯价

44 个模型带有 `long` 长提示词阶梯价，阈值覆盖 32,000、100,000、128,000、199,999、200,000、256,000、272,000 和 512,000 token。Tally 按单次调用的 `prompt = input + cache_read + cache_write` 逐次判断是否越过阈值。整会话汇总行（`kind = "session"`）或多调用合并行（`calls > 1`）无法还原每次请求的提示词长度，因此按基础档计价（若合计超过阶梯阈值，会在明细里标为估算）。Grok 一轮里调用了多次模型的记录也算这种合计：它的日志按一轮、一个型号记一条，Tally 存成 `session`（列表里显示「多次调用合计」），次数仍记 1 次，虽然日志里写了实际几次。

另几个工具的记录也这样标记，但只在日志本身能证明里面不止一次调用时才标：

- **OpenCode、Kilo CLI、MiCode**：一条回复里有两个以上写明了输入量的步骤。
- **Mux**：一次回答的输入（`usage`，全部步骤）大于最后一步的输入（`contextUsage`）。压缩摘要不算。
- **Copilot（VS Code）**：一轮的 `modelTotals` 只有一个型号，且输入和输出都大于最后一次调用的。
- **Cline**：子代理合计之前的状态消息里，有两个以上子代理各自带用量，加起来正好等于合计。

日志证明不了的仍按一次调用算，可能被按长提示加价：Mux 的工具调用和聊天外用量、VS Code 里多型号的轮次和把整轮当作最后一次调用上报的后台、只有一个子代理的 Cline 合计。工具自己报了金额的不受影响。这四条依据的是各工具的公开源码，没有用真实日志核对过。

### Fast、Ultrafast 与 Flex 模式

29 个模型有 `fast` 倍率，4 个有 `ultrafast` 倍率，16 个有 `flex`（0.5 倍）。当读取器在请求模型名上标出 `[fast]`、`[ultrafast]` 或 `[flex]`（Claude Code 读取 `usage.speed == "fast"`；Codex 读取 `thread_settings_applied.service_tier`），或请求的模型名以这些词结尾时（Claude 和 GPT 的 `-fast`、`-ultrafast`，GPT 的 `-flex`、`-priority`），Tally 会乘以对应倍率。

### 分日期调价、闲时折扣与币种

- **分日期调价**：35 个模型带有 `changes`（含 `from` ISO 时间戳），调价前后的历史调用各按当时生效的单价计算。每次变价同时覆盖长提示阶梯、速度档和缓存价。历史价只收厂商官方页给出了数值和日期的；没给钟点的按当天零点算（OpenAI 用太平洋时间，DeepSeek 用 UTC），例如 GPT-5.6 Luna、Terra 在 2026 年 7 月 30 日之前的原价，GPT-5.6 Sol 从 8 月 21 日到 11 月 30 日的优惠价，以及 DeepSeek 2025 年的价格（按高峰时段价，那一年的夜间折扣没算；DeepSeek Chat 到 2025 年 2 月 8 日 16:00 UTC 之前沿用 V2 的价）。
- **闲时折扣**：3 个模型（`deepseek-v4.1-flash`、`deepseek-v4-flash` 和 `deepseek-v4-pro`）支持 5 折闲时价（`offpeak: 0.5`）。在周一至周五 UTC 01:00–04:00 和 06:00–10:00 之外，以及 `prices.json` 的 `peak.holidays` 所列中国法定节假日全天生效。
- **写缓存时长**：29 个模型区分 5 分钟写缓存（`cache_write`）和 1 小时写缓存（`cache_write_1h`），日志里出现 `ephemeral_1h_input_tokens` 时按 1 小时档计价。
- **币种**：25 个模型以人民币（`CNY`）标价，其余以美元（`USD`）标价。人民币模型的每一次调用，按**调用发生那天（北京时间）**的中国人民银行美元兑人民币中间价换算。周末、节假日或文件里还没有当天的价时，用不晚于那天的最近一个。比文件里最早一天（2024 年 12 月 31 日）还早的调用用最早那天的价，并标成估算；比最新一天还晚的用最新一天。所以汇率变了，旧账不会跟着变。价格弹窗显示当天用的汇率和它是哪一天公布的。工具自己报的美元金额、你在页面上填的价格本来就是美元，不再换算。

汇率存在 [`prices.json`](../prices.json) 的 `fx` 里，取自[国家外汇管理局的公开查询页](https://www.safe.gov.cn/AppStructured/hlw/RMBQuery.do)，数值与[人民银行公告](https://www.pbc.gov.cn/zhengcehuobisi/125207/125217/125925/index.html)一致。Tally 运行时不会访问它。发版前手动运行 `python3 contrib/update_rates.py`，只补上次之后的新日子；它只发送两个日期，校验币种、单位和每一步的涨跌，任何一项不对就保持原文件不动。

### 自己改价

网页和应用里可以改一个模型的输入、输出、读缓存、写缓存单价。

- **只有你改过的数字算你的。** 原样保存等于没改。留空表示保持原来的值；要让某一项免费就填 `0`。没改的项继续跟着价表走，人民币价继续按每天的汇率换算。
- 你填的是美元。长提示阶梯、速度档、低价时段和填写时已经排好的调价日期，按价表里它们与当时价格的比例跟着变。以后版本的价表新增的调价记录，不会再改动你填的数。
- 新模型必须填输入和输出；缓存栏留空按输入价算，不当作免费。
- 价表文件要整份查过才会用：每个型号都要有输入和输出价，所有数字不能小于 0，每天的汇率要在可能的范围内。任何一处不对（或文件写了一半），整份都不用，继续用上一份完好的，日志里说明是哪一处；从没读成功过的文件不会被覆盖。
- 退回旧版 Tally 时，你存过的价还在；在旧版里改过的价，再升级后仍然有效。

### 哪些费用没算进去

本地日志里不包含全部计费维度，Tally 选择留空，不做猜测：

- **联网搜索和其他服务端工具按次收费**。
- **区域端点或数据驻留加价**（例如仅美国端点或非全局端点加价）。
- **Batch 批处理折扣**。
- **12 小时写缓存**（OpenAI 的 12 小时写缓存档位未在本地日志和 `prices.json` 中区分）。
- **没有公开价格的模型**：凡是不在 `prices.json` 里且没有 `reported_cost` 的模型，一律显示为**没有价格**，金额按 `$0` 计且把对应 token 标为未定价。Tally 不会替它猜价，也不会把它标成免费。你可以在设置或模型详情里自行填写本地覆盖价（存在 `prices.local.json`）。

## 5. 工具支持情况

下表与 `/api/tools`（[`tally/ingest/__init__.py`](../tally/ingest/__init__.py) 中的 `known_tools`）完全一致：共 **44 个可读工具**（27 个可从日志精确读取，17 个只能读到一部分）和 **20 个读不到的工具**。

| 工具 | 状态 | 核对依据 |
| --- | --- | --- |
| Amp | 从日志精确读取 | 公开代码与样本 |
| Antigravity | 从日志精确读取 | 真实使用核对 |
| Auggie | 从日志精确读取 | 公开代码与样本 |
| Cherry Studio | 部分可读：第 1 版聊天和由此继承的总数没有单次调用记录，不计入。 | 公开代码与样本 |
| Claude Code | 从日志精确读取 | 真实使用核对 |
| Cline | 部分可读：Tally 读到之前就被删除的消息不计入。 | 公开代码与样本 |
| CodeBuddy | 从日志精确读取（CLI） | 公开代码与样本 |
| Codex | 从日志精确读取 | 真实使用核对 |
| Command Code | 部分可读：只有对话回复带 token 数，摘要等后台调用没有记录。 | 公开代码与样本 |
| Copilot (VS Code) | 部分可读：一轮里有多次模型调用时，VS Code 只保留最后一次的输入且不含缓存占比（新版本对部分代理保留完整总数）。 | 公开代码与样本 |
| Copilot CLI | 部分可读：旧版本只在程序正常结束时写总数，中途被杀掉的会话会缺失，且总数记在结束当天。 | 公开代码与样本 |
| Cursor | 从日志精确读取（经 T3 Code 本地账号缓存） | 真实使用核对 |
| DeepSeek Harness | 部分可读：给会话起标题的调用不留用量，不计入。 | 公开代码与样本 |
| Devin | 从日志精确读取 | 公开代码与样本 |
| DS Bot | 从日志精确读取 | 公开代码与样本 |
| Factory Droid | 从日志精确读取 | 公开代码与样本 |
| Gemini CLI | 部分可读：压缩、检查、摘要等后台调用不会写进会话日志。 | 公开代码与样本 |
| Goose | 从日志精确读取 | 公开代码与样本 |
| Grok | 从日志精确读取 | 真实使用核对 |
| GrokBot | 从日志精确读取（经 T3 Code 本地账号缓存） | 公开代码与样本 |
| Hermes | 从日志精确读取 | 公开代码与样本 |
| iFlow CLI | 部分可读：只有无界面运行（`-p`）会记 token，交互式会话写 0，且读缓存未从输入拆出。 | 公开代码与样本 |
| Junie | 从日志精确读取 | 公开代码与样本 |
| Kilo CLI | 从日志精确读取 | 公开代码与样本 |
| Kilo Code | 从日志精确读取 | 公开代码与样本 |
| Kimi Code | 部分可读：Kimi Code 自己估算的调用会被跳过。 | 公开代码与样本 |
| MiCode | 从日志精确读取 | 公开代码与样本 |
| MiniMax Code | 从日志精确读取 | 公开代码与样本 |
| Mistral Vibe | 从日志精确读取 | 公开代码与样本 |
| Mux | 从日志精确读取 | 公开代码与样本 |
| OMP | 从日志精确读取 | 公开代码与样本 |
| Open WebUI | 部分可读：只计入服务端返回了用量的回复；多人共用的服务器会算进所有人的用量。 | 公开代码与样本 |
| OpenClaw | 从日志精确读取 | 公开代码与样本 |
| OpenCode | 从日志精确读取 | 公开代码与样本 |
| Pi | 从日志精确读取 | 公开代码与样本 |
| Qoder | 部分可读：只在使用自有 API 密钥或设置 `QODER_EXPOSE_TOKEN_USAGE=1` 时才会写出 token。 | 公开代码与样本 |
| Qoder CN | 部分可读：只在使用自有 API 密钥或设置 `QODERCN_EXPOSE_TOKEN_USAGE=1` 时才会写出 token。 | 公开代码与样本 |
| Qwen Code | 部分可读：用 Anthropic 登录时，写缓存会算进输入。 | 公开代码与样本 |
| Roo Code | 部分可读：上下文压缩只记金额不记 token，这部分 token 不计入。 | 公开代码与样本 |
| Step Code | 从日志精确读取 | 公开代码与样本 |
| WorkBuddy | 从日志精确读取 | 公开代码与样本 |
| ZCode | 部分可读：只读数据库，不读旧版本的日志。 | 公开代码与样本 |
| Zed | 部分可读：每条线程只记一个累计总数，全算在创建当天；起标题的调用不计入。 | 公开代码与样本 |
| Zoo Code | 部分可读：上下文压缩只记金额不记 token，这部分 token 不计入。 | 公开代码与样本 |
| Amazon Q Developer CLI | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Baidu Comate | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Doubao / MarsCode | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Raycast AI | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Tongyi Lingma | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Trae | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Trae CN | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Warp | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Windsurf | 读不到：用量存在厂商服务器上，这台电脑里没有。 | - |
| Aider | 读不到：只有工具自己的估算。 | - |
| Continue | 读不到：只有工具自己的估算。 | - |
| Codebuff | 读不到：只有积分或金额，没有 token。 | - |
| Crush | 读不到：只有积分或金额，没有 token。 | - |
| Chatbox | 读不到：数字旁没有时间或模型，或者已经算在发起请求的工具里。 | - |
| LM Studio | 读不到：数字旁没有时间或模型，或者已经算在发起请求的工具里。 | - |
| Ollama | 读不到：数字旁没有时间或模型，或者已经算在发起请求的工具里。 | - |
| trae-agent | 读不到：在电脑上没有固定的存放位置。 | - |
| CodeBuddy IDE extension | 读不到：厂商没说明记录的格式，欢迎发给我们一份样本。 | - |
| Kiro | 读不到：厂商没说明记录的格式，欢迎发给我们一份样本。 | - |
| Muse Code | 读不到：厂商没说明记录的格式，欢迎发给我们一份样本。 | - |

## 6. 任何本地统计工具都无法知道的事

- **第一次运行前就已经被删掉的日志。** 例如 Claude Code 默认 30 天清理旧日志。Tally 读过之后再删文件，历史数字会保留在数据库里；在 Tally 第一次见到它之前就被删掉的记录，则无法找回。
- **只把用量存在厂商服务器上的工具。** 网页聊天、手机 App，以及不在本地写 token 日志的云端 IDE，不登录它们的服务器就读不到。
- **没有装 Tally 的其他电脑上的用量。** 没装 Tally（或者采集器还没上报）的机器自然不会出现在总数里。使用汇总服务器时，Tally 会标出超过 `stale_hours` 没消息的机器，提醒你哪台缺席了。

## 7. 和其他工具的对比

我们在 **2026 年 12 月 28 日**用 **30 个构造日志用例**（Claude Code 9 个、Codex 16 个、Gemini CLI 5 个）测试了 Tally 和另外 12 个本地统计工具。每个用例都在空库、断网环境下核对 token 总数。完整用例、推导过程、安装包校验和与结果见 [`contrib/compare/results.md`](../contrib/compare/results.md) 和 [`contrib/compare/README.md`](../contrib/compare/README.md)。

| 工具 | 实测版本 | 参与测试的日志家族 | 正确 / 参测 |
| --- | --- | --- | ---: |
| Tally | `2.5` | Claude、Codex、Gemini | 30 / 30 |
| ccusage | `20.1.5` | Claude、Codex、Gemini | 29 / 30 |
| CodeBurn | `0.10.1` | Claude、Codex、Gemini | 29 / 30 |
| AgentsView | `0.53.0` | Claude、Codex、Gemini | 27 / 30 |
| toktrack | `2.23.1` | Claude、Codex、Gemini | 27 / 30 |
| Tokscale | `4.28.0` | Claude、Codex、Gemini | 25 / 30 |
| Splitrail | `3.13.3` | Claude、Codex、Gemini | 25 / 30 |
| TokenView | `2.1.0` (`943036e`) | Claude、Codex、Gemini | 21 / 30 |
| T3 Code 解析器 | `9469342` | Claude、Codex | 25 / 25 |
| CodexBar | `0.88.3` | Claude、Codex | 22 / 25 |
| claude-usage | `1.7.1` (`3190288`) | Claude、Codex | 20 / 25 |
| token-tracker | `0.5.9` | Claude、Codex | 16 / 25 |
| Claude Code Usage Monitor | `4.0.2` | Claude | 9 / 9 |

在全部跑完三类日志的工具里，Tally 是唯一没有算错的；T3 Code 的解析器在它支持的 Claude 和 Codex 两类日志里也全部算对；Claude Code Usage Monitor 在它支持的 Claude 日志里也全部算对。

在 **2026 年 12 月 29 日**单独加测的 Antigravity 用例中（预期总数 **103**，其中文本记录为 96，SQLite 用量消息另加 7 个写缓存 token），Tally、ccusage、Tokscale、toktrack、CodeBurn 和 T3 Code 解析器得出 103，Splitrail、AgentsView 和 TokenView 得出 96。

我们自己写的用例集谈不上中立：我们自然会测到自己已经踩过的坑。如果你在真实日志里发现 Tally 算错了，或者认为某个用例的预期总数有误，欢迎提 issue，这正是我们需要的 bug 报告。

在本地仓库复现这套测试：

```sh
# 只跑 Tally（需要 Python 3.10+）
python3 contrib/compare/run.py --tally-only

# 在 macOS 上跑所有已安装的工具（安装方式见 contrib/compare/README.md）
python3 contrib/compare/run.py
```

## 8. 自己核对

### 查看任意数字背后的每一次调用

1. 在总览页点开**明细**（也可以点开某家公司，选中某个模型，点**查看调用明细**；或者在**会话**里选中一条会话，点**查看调用明细**）。
2. 点开任意一条调用，即可看到实际返回的型号、思考强度、总 token、折算金额、四项 token 拆解（读缓存、写缓存、未命中缓存输入、输出）、缓存命中率、时间、耗时、工具、会话和项目。

### 和官方账单核对

1. 打开**设置**，把**时区**切换为 **UTC**（大多数 API 服务商按 UTC 自然日出账）。
2. 在时间菜单选择**自定义**，选定账单对应的起止日期。
3. 筛选出使用这张 API 密钥的模型或工具。
4. 先按四项（未命中输入、读缓存、写缓存、输出）逐项核对 token 总数，再核对金额。如果账单里包含联网搜索费、区域加价、批处理折扣、12 小时写缓存、赠送额度，或者有没装 Tally 的机器和客户端调用过同一把密钥，金额就会有差额。
