<p align="center"><img src="./web/icon.svg" width="96" alt="" /></p>

<h1 align="center">Tally</h1>

<p align="center">你的 AI 编程工具用了多少：用量、按 API 价折算的金额、速度，还有真正回答你的是哪个型号。<br />
全在你自己的电脑上算，读的是本来就有的日志。</p>

<p align="center"><a href="./README.md">English</a> · 几台电脑合成一页 · Mac 应用和网页 · 十种语言 · 不用注册，不装别的东西</p>

![总览：总用量和折算金额、每日走势、几家公司，其余内容一点即达（虚构数据）](./docs/screenshots/overview-zh.webp)

## 开始用

**Mac 应用**：把仓库克隆下来，运行 `sh mac/build.sh`（macOS 15 以上，要装 Xcode 和 [uv](https://docs.astral.sh/uv/)），再打开 `mac/build/Tally.app`。菜单栏上是今天的金额，点开就是详情。

**在浏览器里用**（macOS 或 Linux，装了 [uv](https://docs.astral.sh/uv/)）：

```sh
# 页面在 http://127.0.0.1:8787
uvx --python 3.14 --from git+https://github.com/JasonHMY/tally tally

# 先用虚构数据看看
uvx --python 3.14 --from git+https://github.com/JasonHMY/tally tally --demo
```

没有 uv 就把仓库克隆下来，运行 `./run.sh`。只要 Python 3.10 以上，别的都不用装；只有 Codex 自己压缩过的旧会话（`.jsonl.zst`）要 Python 3.14 或 `zstd` 命令才读得了。

第一次打开要把日志读一遍，可能要几分钟；以后只读新增的部分。

## 几台电脑合成一页

<p align="center"><img src="./docs/screenshots/film-zh.webp" width="480" alt="三台电脑各自的金额合成菜单栏上的一个总数；面板里可以一起看，也可以只看一台（虚构数据）" /></p>

笔记本、台式机、服务器各有各的日志，谁也不知道别的电脑用了多少。Tally 把它们算成一个数。

- 每台电脑上有个小程序，每十分钟把数字送到你自己的服务器。
- 页面可以合起来看，也可以只看一台。
- 同一次调用两台电脑都有记录，也只算一次。
- 哪台电脑太久没有消息，页面会说出来，免得把缺了一台当成今天花得少。
- 这个页面只有在你自己的 [Tailscale](https://tailscale.com) 网络里才打得开。

[安装步骤](./docs/hub.md)（英文）。只有一台电脑就不用装这些。

## 能看到什么

总览默认保持简洁：只显示总数（用量和折算金额）、走势、几家公司，其余内容一点即达。点开某家公司能展开旗下模型，点旁边的入口就能进入完整页面（也可以在设置里把任意板块固定到总览）：

- **总览**：用量、折算金额、速度、首次响应时间，按小时或按天，分到每家公司、每个模型。
- **额度**：每个套餐还剩多少、什么时候恢复、照现在的速度够不够用到那时。Claude Code 和 Codex 自己就能显示；别的工具要同一台电脑上装有 [T3 Code](https://github.com/pingdotgg/t3code) 或 [CodexBar](https://github.com/steipete/CodexBar)。
- **模型**：每个模型的用量，以及每次回答里写着的具体型号。
- **会话**和**明细**：哪段对话、哪个项目用了多少，细到每一次请求。
- **缓存**：多少输入来自缓存，钱花在了哪一部分。
- **机器**和**工具**：按机器和按工具查看用量，并可直接查看哪些工具能读、哪些读不到。

### 具体型号

![三个型号，分别标着新、灰度和变体（虚构数据）](./docs/screenshots/share-models-zh.webp)

你选的是一个名字，回答里写的往往更具体。Tally 两个都记下来，工具记了思考强度的也一起显示；新出现的、自称试用或预览的、和平常名字不一样的，会单独列出来。如果回答你的不是你选的那个模型，它也会说明。

它只能显示工具写进日志的内容。服务商换了模型却没换型号，就看不出来。

### 菜单栏

![菜单栏上是额度还剩多少，点开是面板（虚构数据）](./docs/screenshots/share-mac-zh.webp)

应用里是同样的数字，用的都是系统自己的控件。它可以自己读这台 Mac 的日志，也可以显示另一台机器上的数字。见 [mac/](./mac/README.md)（英文）。

### iPhone 和小组件

还剩多少额度、用了多少，可以做成小组件放在主屏幕、锁屏和 Mac 桌面上，各有五种样式。iPhone 和 iPad 应用能看到全部内容，数字来自你的服务器，要自己用 Xcode 编译：[ios/](./ios/README.md)（英文）。

## 隐私

- 日志只读，不改。
- 只在一台电脑上用时，什么都不会送出去：页面只在 `127.0.0.1`，也不从网上加载任何东西。
- 用了服务器汇总时，送出去的是时间、编号、工具名和模型名、数字、对话标题（有的工具拿一句摘要当标题）、项目文件夹和额度用了多少，不送对话内容。[具体格式](./docs/protocol.md)（英文）。

## 语言

简体中文、繁體中文、English、日本語、한국어、Español、Français、Deutsch、Português (Brasil)、Русский，网页和应用都有，数字和日期也按各自的习惯写。打开时跟着浏览器的语言走。[改一句或添一种](./CONTRIBUTING.md#languages)（英文）。

## 怎么算

总用量等于没命中缓存的输入、读缓存、写缓存和输出之和（思考 token 算在输出里）。
流式副本、分叉续接、计数器归零以及跨工具、跨机器的重复记录都会去重，一次模型调用只算一次。
金额按每次调用的官方 API 刊例价计算，工具自己报了服务商实付金额时优先采用；完整规则和 30 个用例的横向对比见 [Tally 怎么算](./docs/counting.zh-CN.md)。

## 价格

金额是同样的用量按各家 API 价格要花多少，不是你的订阅实际收了多少。[`prices.json`](./prices.json) 收录了 30 家服务商的 231 个模型，单位是每百万 token 多少美元，每一条都写着出处和读取日期，页面上也能改。长提示加价、快速与低价模式、到某天才生效的价格、DeepSeek 的低价时段，都按厂商的价目表逐次计算；只用人民币标价的，按文件里那一个注明日期的央行中间价换算。没有价格的模型会标出来，不会当成免费。

## 支持的工具

Tally 可以从本地日志读取 **44 个工具**（27 个精确读取，17 个部分可读；另有 20 个读不到的工具列在应用里和 [docs/counting.zh-CN.md](./docs/counting.zh-CN.md#5-工具支持情况) 中）：

Amp、Antigravity、Auggie、Cherry Studio、Claude Code、Cline、CodeBuddy、Codex、Command Code、Copilot (VS Code)、Copilot CLI、Cursor、DeepSeek Harness、Devin、DS Bot、Factory Droid、Gemini CLI、Goose、Grok、GrokBot、Hermes、iFlow CLI、Junie、Kilo CLI、Kilo Code、Kimi Code、MiCode、MiniMax Code、Mistral Vibe、Mux、OMP、Open WebUI、OpenClaw、OpenCode、Pi、Qoder、Qoder CN、Qwen Code、Roo Code、Step Code、WorkBuddy、ZCode、Zed、Zoo Code。日志位置和环境变量见[英文说明](./README.md#supported-tools)。

## 来源

Tally 建立在 [TokenView](https://github.com/Fei2411/TokenView) 之上，这些日志大多是它先弄清楚怎么读的。见 [NOTICE](./NOTICE)。许可是 [Apache License 2.0](./LICENSE)。
