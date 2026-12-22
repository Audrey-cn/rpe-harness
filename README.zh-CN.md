<div align="center">

<img src="docs/banner.svg" alt="RPE-Harness — 本地可验证执行与审批内核" width="100%">

<br />

[![CI](https://github.com/Audrey-cn/rpe-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/Audrey-cn/rpe-harness/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/Audrey-cn/rpe-harness)](https://github.com/Audrey-cn/rpe-harness/releases/latest)

[`v2.4.1`](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1) · `Linux (bwrap) / macOS (seatbelt) / Windows（Job Object；支持进化和资产）` · `Stdio MCP + 本地审批台` · `6 ready + 1 adapter-gated 合约 + 插件 SDK` · [当前源码 · MITNC-1.0](LICENSE)

<p><a href="README.md"><strong>English</strong></a> | <strong>简体中文</strong></p>

<p>
  <a href="#-rpe-harness-能为你的编程-agent-带来什么">为什么用 RPE</a> ·
  <a href="#-核心架构">核心架构</a> ·
  <a href="#-竞品对比">竞品对比</a> ·
  <a href="#-五组历史测试">历史测试</a> ·
  <a href="#-快速上手">快速上手</a> ·
  <a href="#-诚实的当前边界">当前边界</a>
</p>

</div>

---

## 🎯 RPE-Harness 能为你的编程 Agent 带来什么？

**RPE-Harness** 是本地可验证执行与审批内核。它在你的本机执行编程 Agent 提出的确定性数据清洗与变换操作（CSV / JSON / env / SQLite）。它使用一个 SQLite 账本和两个运行时依赖（`openpyxl`、`cloudpickle`），无需常驻服务；测试与 lint 工具仅随可选的 `.[dev]` 安装。

- **💰 让模型给出规则，本机处理数据。** 例如 CSV 去重时，模型只需给出键列，执行器逐行处理文件。实际 Token 用量取决于任务和接入方式，见[五组历史记录](reports/v2.3.2/long-horizon-benchmark/README.md)。
- **⚡ 核对交付结果。** 发布前按合约检查输出，例如 CSV 编号 `0041` 的前导零和 JSON 数值 `1.0` 的写法。业务规则本身仍需复核。
- **🎯 先审阅，再执行。** 宿主用 `HostAPI` 将确认绑定到提案版本和摘要。参数变更后需要重新确认。

### 目标用户与不适用场景

**目标用户：** 需要在本机对数据文件做可审计、可验证变换的开发者与平台工程师，以及在自有可信宿主中嵌入 RPE 审批与执行内核的集成者。

**能力面：** 仅确定性数据清洗与变换——CSV 去重与过滤、JSON 格式化与修补、env 文件编辑、只读 SQLite 查询导出。它**不是泛编程或文件操作平台**：不执行任意脚本或生成代码，不做仓库级改写，也不替代编程 Agent 的通用文件工具。

**不适用场景：**

- 一次性或任意编程任务（请使用宿主原生工具或经审阅的脚本）；
- 多 Agent 图编排、长期持久化云工作流或分布式调度；
- 没有独立 OS 用户隔离的多租户不可信场景（声明的威胁模型是单一可信宿主用户，见 Honest Limits）；
- 需要与本机任意同 UID 进程隔离的场景（RPE 不提供强于宿主 OS 及 ACL 的沙箱）；
- 超出目录中 7 个合约（6 个就绪 + 1 个需适配器）的任务：可编写 `ContractPlugin`，或使用配合宿主权限与审批的普通脚本。

---

## 🏗 核心架构

```mermaid
flowchart LR
    U["自然语言任务 + 授权来源"] --> C2["C2 SourceResolver\n(0-Token 门禁：found / needs_user / conflict / stale / forbidden)"]
    C2 -->|仅透传授权事实| LLM["任意大模型 / 宿主\n(MiMo · DeepSeek · GPT · Gemini)"]
    LLM -->|无权执行草案| C4S["C4 HostAPI.start_task\n(operation_id + generation=1)"]
    C4S --> C4C["C4 HostAPI.confirm_task\n(仅宿主可构造 TrustedHostAction + Digest 绑定)"]
    C4C --> EXEC["确定性执行器\n(原子取消围栏 · 禁止覆盖输出)"]
    EXEC --> ORACLE["独立产物 Oracle\n(Hash + 词法 + 行序不变量复算)"]
    ORACLE -->|验真通过| PUB["独占原子发布 + SQLite 审计回执"]
```

### 核心能力矩阵（`v2.4.1`）

| 模块 | 代码入口 | 核心保证 |
| :--- | :--- | :--- |
| **零依赖 Stdio MCP + 本地审批台** | [`mcp_server.py`](src/rpe_harness/mcp_server.py) · [`inbox.py`](src/rpe_harness/inbox.py) | `rpe-harness mcp` 纯标准库 JSON-RPC 2.0 接入 **Claude Code、Codex CLI、Cursor 等 MCP stdio 客户端**（仅暴露模型安全工具）；配套 `rpe-harness inbox`（终端一键审批）与 `rpe-harness inbox --web`（仅回环绑定 + CSRF 校验的暗色单页 Web 审批台），打通人机确认最后一公里。 |
| **声明式合约插件 SDK (`rpe.contract/v1`)** | [`contract_sdk.py`](src/rpe_harness/contract_sdk.py) · [`dev_contracts.py`](src/rpe_harness/dev_contracts.py) · [`proposal_worker.py`](src/rpe_harness/proposal_worker.py) | 内置目录列出 7 个合约：6 个默认 `ready`（`tabular.deduplicate`、`tabular.filter`、`json.normalize`、`json.patch`、`env.patch`、`sqlite.query_export`），`xlsx.inspect` 需适配器（未配置适配器时报告 `unsupported` / `no_adapter`）。可通过 `entry_points` 注册自定义合约。 |
| **C2 · 窄授权来源补取** | [`source_resolver.py`](src/rpe_harness/source_resolver.py) | 只读取授权来源中的指定字段。遇到缺失、冲突、过期或权限不足时，在本机返回状态，无需调用模型。 |
| **C4 · 宿主无关任务门面** | [`host_api.py`](src/rpe_harness/host_api.py) · [`operations.py`](src/rpe_harness/operations.py) · [`host_cli.py`](src/rpe_harness/host_cli.py) | 7 个标准方法（`start / show / confirm / execute / cancel / reconcile / handoff`）+ 薄 JSON CLI（`rpe-harness host ...`）；不导入任何 Agent 循环，复用同一 SQLite 账本。 |
| **C4 · 原子取消 vs 发布竞态** | [`storage.py`](src/rpe_harness/storage.py) · [`server.py`](src/rpe_harness/server.py) · [`file_lock.py`](src/rpe_harness/file_lock.py) | 幂等 CLI（`runs cancel`）与回环 HTTP（`POST /runs/<id>/cancel`）；立即围栏发布，已进入发布则如实返回 `too_late`；内置 `fcntl`（POSIX）+ `msvcrt`（Windows）跨平台有界轮询锁：50ms→2s ±20% 抖动退避、默认 300s，超时返回结构化可重试 `lock_timeout`。 |
| **DSH / Cordis 薄适配器** | [`integrations/dsh/`](integrations/dsh/) | 零依赖 Node.js ESM 参考适配器：通过 `execFile` 调用 `rpe-harness host`，注入不可伪造的宿主身份（`host_id`、`owner`、`session_id`、`turn_id`、`tool_call_id`），把模型工具与宿主专属动作分开，并支持跨宿主交接（新宿主上下文与重新授权）。见 [DSH 适配器说明](integrations/dsh/README.md)。 |
| **Hermes 原生插件** | [`integrations/hermes/`](integrations/hermes/) | Hermes 原生插件（不是 `host` 薄桥）：提供 `rpe_task` 工具、观测 hooks（`on_session_start`、`pre/post_llm_call`、`pre/post_tool_call`、`pre/post_api_request`、会话事件），经 `rpe-harness events submit` 与按次认证的回环 broker 提交事件，并由独立的事后 gate 重新读取持久回执与产物。见 [Hermes 集成说明](integrations/hermes/README.md)。 |
| **三平台原生隔离与签名资产** | [`evolution/sandbox.py`](src/rpe_harness/evolution/sandbox.py) · [`assets/`](src/rpe_harness/assets/) | 覆盖三平台原生隔离后端：macOS `sandbox-exec`、Linux `bwrap`（`--unshare-pid` + 只读输入挂载）与 Windows 原生 **Win32 Job Object**（纯 `ctypes` 挂起绑定 + 硬内存上限 + `ActiveProcessLimit=1` + 进程树随句柄销毁），通过 `sandbox_capabilities()` 诚实声明每平台边界，配合 SHA-256 / RSA-SHA256 资产签名验真。2.6 起进化和资产动词可在 Windows 上运行（使用句柄级 no-follow / reparse-point 路径校验），隔离边界仍以上述 Windows 声明为准。 |
| **两轮独立红队安全硬化（`v2.3.1–v2.3.2`）** | [`tests/test_v231_hardening.py`](tests/test_v231_hardening.py) · [`tests/test_v232_hardening.py`](tests/test_v232_hardening.py) | 经两轮独立只读红队审计并补齐 **264 项专项硬化回归测试**：`server.py` 与 `inbox.py` 全量防 DNS 重绑定（回环 `Host`/端口与同源 `Origin` 校验）及防点击劫持头（`frame-ancestors 'none'`）、沙箱有界 `read_regular_file` 防 FIFO/软链逃逸、SQLite 冻结快照 + `set_progress_handler` 递归步数熔断、MCP stdio 非法 UTF-8 与深层嵌套容错。 |

### 宿主支持状态

| 宿主 / 客户端类型 | 集成方式 | MCP / 原生插件状态 |
| :--- | :--- | :--- |
| Claude Code · Codex CLI · Cursor · 其他 MCP stdio 客户端 | `rpe-harness mcp`（stdio MCP） | **MCP：** 支持；仅暴露模型安全工具，审批留在带外（`rpe-harness inbox` 或 `HostAPI`） |
| DSH / Cordis | [`integrations/dsh/`](integrations/dsh/) Node.js `execFile` 参考适配器（调用 `rpe-harness host`） | **适配器（非 MCP、非原生插件）：** 需源码检出的参考桥接；未发布到 npm |
| Hermes | [`integrations/hermes/`](integrations/hermes/) 原生插件 + `rpe-harness hermes run` | **原生插件：** 经 `rpe_task`、hooks、events submit/broker 与独立 gate 支持；不为 Hermes 提供 MCP 服务配置或 MCP 测试套件 |
| 自定义宿主 | `HostAPI` / `rpe-harness host ...` JSON CLI | **嵌入 API：** 支持；只能在宿主真实审批回调中构造 `TrustedHostAction` |

---

## ⚖ 竞品对比

下表版本与日期核对于 2026-12-16；外部项目迭代较快，请以所附发布页为准。RPE 刻意保持窄域，因此同时列出两个常用对照基线：编程宿主自带的原生工具与权限，以及直接用脚本。

| 维度 | **LangGraph 1.3.3**（[PyPI](https://pypi.org/project/langgraph/1.3.3/)，2026-12-12） | **Temporal 1.38.0**（[PyPI](https://pypi.org/project/temporalio/1.38.0/)，2026-12-09）/ **Trigger.dev SDK 4.9.8**（[npm](https://www.npmjs.com/package/@trigger.dev/sdk/v/4.9.8)，2026-12-15） | **PydanticAI 2.81.0**（[PyPI](https://pypi.org/project/pydantic-ai/2.81.0/)，2026-12-11） | **宿主原生工具与直接脚本**（基线） | **RPE-Harness 2.4.1**（[发布说明](docs/releases/2.4.1.zh-CN.md)，2026-12-12） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **分组 / 核心定位** | Agent 编排框架：多 Agent 状态图 | 持久化工作流服务 / 托管任务运行时 | 类型化 Agent SDK | 编程 Agent 原生工具 + Python/shell 脚本 | **本地可验证执行与审批内核，面向确定性数据清洗/变换（CSV/JSON/env/SQLite）** |
| **运行依赖** | 框架 + Checkpointer | Temporal 服务与 Worker；Trigger.dev 云端或自托管 Worker | SDK + 你的运行时 | 宿主 OS 提供的一切 | **零常驻服务 · 单 SQLite 账本 · 2 个运行时依赖（`openpyxl`、`cloudpickle`）；dev 工具仅在 `.[dev]`** |
| **HITL 审批边界** | 图内 `interrupt()` 节点；审批 UI 由应用提供 | 工作流 Waitpoint / 自写审批代码 | 由应用配置的工具审批 | 宿主按命令或工具调用弹出权限确认 | **仅宿主可构造、绑定提案 generation 与 digest 的 `TrustedHostAction`；确认与执行不进入 MCP 或模型工具** |
| **宿主原生权限 / 沙箱 / 审批** | 无内置 OS 沙箱或权限层；工具节点以应用自身权限运行，审批 UI 由应用提供 | Worker 以你授予的凭据与 OS 权限运行；审批是工作流代码；隔离取决于部署 | 无内置 OS 沙箱或审批 UI；工具在你的进程内以你的权限运行 | 宿主权限提示、OS 沙箱/ACL 与逐命令审批直接生效；审批按动作而非绑定不可变提案摘要 | **审批：宿主独占、绑定摘要的 `TrustedHostAction`。执行：仅固定目录合约（无任意 shell/代码工具）。候选隔离：OS 后端（macOS `sandbox-exec`、Linux `bwrap`、Windows Job Object）并声明边界；Windows 文件系统/网络沿用宿主 ACL；不对任意同 UID 代码提供沙箱。** |
| **直接用脚本** | 工具节点通常就是普通函数/脚本；框架增加编排而非结果验证 | Activity/任务就是你写的代码；平台增加持久化与重试而非结果验证 | 工具是函数/脚本；SDK 增加类型化调用而非独立结果检查 | **确定性编辑最简单的基线：** 完全灵活、无额外进程，但测试、原子无覆盖写入与审计记录都要自己写。适合一次性或任意任务 | **仅对受支持合约**，RPE 增加摘要绑定审批、独立 Oracle、原子无覆盖发布与 SQLite 审计回执。一次性或任意任务更适合经审阅的脚本配合宿主审批/沙箱。取舍：合约范围固定且多一步审批。 |
| **结果验收方式** | 用户自写节点逻辑 | 工作流代码 | Schema 校验 + LLM-as-a-judge 或应用逻辑 | 完全取决于脚本/宿主；无共享 Oracle 或账本 | **独立确定性 Oracle + 独占原子无覆盖发布 + SQLite 回执** |
| **跨平台** | Python / JS | 服务端与 Worker（云端/Docker/自托管） | Python / TS | 取决于宿主 OS | **Linux · macOS · Windows（内置合约；进化/资产支持，隔离边界见诚实声明）** |
| **不适用场景** | 不需要图运行时的场景 | 不需要持久化分布式工作流执行的场景 | 不需要类型化 Agent SDK 的场景 | 需要审批、执行与产物验证之间可审计绑定的场景 | **任意编程/重构、shell 自动化、多 Agent 编排、长期云工作流、多租户不可信使用，以及超出 7 个固定合约（6 个就绪 + 1 个需适配器）的任务** |

来源（访问于 2026-12-16）：[LangGraph 文档](https://docs.langchain.com/oss/python/langgraph/overview) · [Temporal 文档](https://docs.temporal.io/) · [Trigger.dev 文档](https://trigger.dev/docs) · [PydanticAI 文档](https://pydantic.dev/docs/ai/) · [RPE-Harness 2.4.1 发布说明](docs/releases/2.4.1.zh-CN.md)。原表中的 "TrueForge" 条目因无法找到可核验的版本与来源已移除。

---

## 📊 五组历史测试

> **历史数据。** 下表保留 2026-11-27 的 `v1.18.0` 与 `v2.3.2` 记录。本次修订未重跑模型；C3 记录没有归档原始提示、原始回复与响应模型身份。这些数字是带有上述限制的历史记录，不是当前性能主张。

### C3 小文件对照（`v1.18.0`–`v1.19.0`，2026-11-27）

2026-11-27 的[小文件测试](reports/v1.18.0/c3-multimodel-comparison/README.md)每个模型包含 4 项受控任务：**2 项正向确定性执行任务**（`dispatch-tabs` CSV 变换与 `json-lexical-minify`）和 **2 项负例边界探针**（`pending-account-key` 与 `conflicting-sources`）。五次模型运行中，两条路径每个模型均通过 4/4 项检查（合计 20/20），通过数本身不具备区分度。拆分后的数字由未改动的 `results.json` 重算，见[更正说明](reports/v1.18.0/c3-multimodel-comparison/correction.json)。

**正向任务（2 项；默认降幅）。** 默认降幅只覆盖两项正向执行任务。此前合并两种任务的降幅混入了两个零 token 探针（例如 MiMo 的 `−64.4%` = 309/869 token），只保留在历史 `results.json` 与历史报告中，不再作为默认口径。

| 模型 | 接入形态 | RPE 通过率 | 原生通过率 | RPE 用量 | 原生用量 | 降幅（正向任务） |
| :--- | :--- | :---: | :---: | ---: | ---: | ---: |
| **`qwen4-max`**（Alibaba 千问） | 原始 API | **2/2** | 2/2 | **362 tok** | 575 tok | **−37.0%** |
| **`mimo-v2.6-pro`**（Xiaomi） | 原始 API | **2/2** | 2/2 | **309 tok** | 589 tok | **−47.5%** |
| **`deepseek-chat`**（DeepSeek） | 原始 API | **2/2** | 2/2 | **219 tok** | 364 tok | **−39.8%** |
| **`gpt-6.1-sol`**（OpenAI） | `codex-cli` Agent 外壳 | **2/2** | 2/2 | **28,156 tok** | 51,001 tok | **−44.8%** |
| **`Gemini`**（Google） | Antigravity 子代理 | **2/2** | 2/2 | **159 chars** *(2 次调用)* | 157 chars *(2 次调用)* | **+1.3% 字符** *(底层 token 未暴露)* |

**负例探针（2 项；RPE 本地拦截）。** 两个探针中，RPE 的 C2 来源解析在本机返回 `needs_user` / `conflict`，**0 次模型调用、0 token**；原生路径调用模型，但也通过了两项探针。

| 模型 | 接入形态 | RPE 通过率 | 原生通过率 | RPE 用量 | 原生用量 |
| :--- | :--- | :---: | :---: | ---: | ---: |
| **`qwen4-max`**（Alibaba 千问） | 原始 API | **2/2** | 2/2 | **0 次调用 · 0 tok** | 310 tok |
| **`mimo-v2.6-pro`**（Xiaomi） | 原始 API | **2/2** | 2/2 | **0 次调用 · 0 tok** | 280 tok |
| **`deepseek-chat`**（DeepSeek） | 原始 API | **2/2** | 2/2 | **0 次调用 · 0 tok** | 177 tok |
| **`gpt-6.1-sol`**（OpenAI） | `codex-cli` Agent 外壳 | **2/2** | 2/2 | **0 次调用 · 0 tok** | 37,085 tok |
| **`Gemini`**（Google） | Antigravity 子代理 | **2/2** | 2/2 | **0 次调用 · 0 字符** | 46 字符 *(2 次调用)* |

**如何读表。**

- **2 正例 + 2 负例探针。** 两个负例探针只测试缺失或冲突来源的本地拒绝；两条路径按各自规则均为 4/4，因此公布的 20/20 全绿在探针上没有区分度。探针中 RPE 不调用模型、不消耗 token，原生路径则消耗了 token 或输出字符。
- **接入口径。** Codex CLI 的 token 统计包含完整的 CLI 系统提示、工具定义与启动开销，只能在同一外壳内纵向对比，不能与原始 Chat API 的绝对值混比。Gemini 经 Antigravity 子代理未暴露底层 token 用量，只记录输出字符数与调用次数；在正向任务上 RPE 反而多出 2 个输出字符（+1.3%），并非降幅。
- **不可外推。** 以上是 2026-11-27 的 `v1.18.0`–`v1.19.0` 历史记录，输入为小规模受控任务（6 行 CSV / 7 行 JSON），未归档原始提示、回复、响应模型身份或 `scoring_version`。不能外推到会话成本、服务商计费或大规模多小时无人值守任务。

### `v2.3.2` 历史测试 · **historical scoring** · 七步对照与三项额外检查

> **historical scoring（历史评分口径）。** 这些记录使用先于 `independent-seed/v2` 的历史评分规则；新版评分器在实验之后才引入独立参照。原始 JSON 保留遗留字段 `wall_time_speedup_x`，它表示 7 步直出与 10 步 RPE 的耗时比，并非七步加速比；[v2.3.2 更正记录](reports/v2.3.2/long-horizon-benchmark/correction.json)记录了该口径与缺失的响应模型/评分版本信息，未改动历史字节。

2026-11-27 的五次模型运行覆盖 SQLite 导出、CSV 去重与过滤、JSON 修改与压缩、环境文件修改和来源冲突检查。按各自的判定规则，七项共同步骤中，直出通过 **24/35**，RPE 通过 **35/35**。模型名链接到原始记录。

| 模型与入口 | 直出通过 | RPE 通过 | 直出未通过的步骤 | 直出用量 → RPE 用量 | 降幅 |
| :--- | ---: | ---: | :--- | ---: | ---: |
| [Qwen4 Max · API](reports/v2.3.2/long-horizon-benchmark/results.json) | 5/7 | 7/7 | CSV 去重、过滤 | 35,209 → 709 Token | 98.0% |
| [MiMo v2.6 Pro · API](reports/v2.3.2/long-horizon-benchmark/results-mimo-v2.6-pro.json) | 4/7 | 7/7 | CSV 去重、过滤、环境文件修改 | 33,819 → 727 Token | 97.9% |
| [DeepSeek Chat · API](reports/v2.3.2/long-horizon-benchmark/results-deepseek-chat.json) | 5/7 | 7/7 | CSV 去重、过滤 | 23,119 → 494 Token | 97.9% |
| [gpt-6.1-sol · Codex CLI](reports/v2.3.2/long-horizon-benchmark/results-gpt-6.1-sol.json) | 5/7 | 7/7 | CSV 去重、环境文件修改 | 112,981 → 75,232 Token | 33.4% |
| [Gemini · Antigravity](reports/v2.3.2/long-horizon-benchmark/results-gemini.json) | 5/7 | 7/7 | CSV 去重、过滤 | 22,482 → 632 输出字符 | 97.2% |

**如何读表。** [当时的脚本](https://github.com/Audrey-cn/rpe-harness/blob/b8719731151d5d581fc8d846cdf1f2ae015be516/scripts/long_horizon_benchmark.py)用 RPE 文件核对部分直出结果，两条路径的提示与判定标准不同。RPE 在 JSON 压缩和冲突检查时无需调用模型。Codex CLI 的统计包含启动提示和工具定义，Gemini 仅提供输出字符数。每行只能按该次运行理解，无法据此预测日常成本或独立准确率。

**另计的三项检查。** 仅 RPE 测试了破坏性 SQL 拦截、过期确认与取消、MCP 与本地审批台联动，共通过 **15/15**。历史耗时比较包含这三步。[完整报告与勘误](reports/v2.3.2/long-horizon-benchmark/README.md)保留原始耗时并解释与[新版 `independent-seed/v2` 评分脚本](https://github.com/Audrey-cn/rpe-harness/blob/db60cffb6fbe48f69d8e85e884440083eb441914/scripts/long_horizon_benchmark.py#L597-L620)的区别。

---

## 🚀 快速上手

### 1. 安装（Linux / macOS / Windows 通用）

使用 Python 3.11 或更高版本，在虚拟环境中安装 [`v2.4.1` 正式版](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1)。升级前请阅读[备份与回退说明](docs/releases/2.4.1.zh-CN.md)，回退至原发行版 `v2.3.2` 需使用升级前快照。

**PyPI 状态：** `rpe-harness` **尚未发布到 PyPI**——在首次确认发布前不要依赖 `pip install rpe-harness`。发布工作流已按 TestPyPI → PyPI OIDC Trusted Publishing 准备（含 attestations、无长期令牌），但实际发布仍需要仓库 environments/Trusted Publisher 配置与明确确认。在此之前请使用下方 GitHub Release wheel；2.5 发布后首选命令为 `python -m pip install rpe-harness==2.5.0`（具体版本在发布时确定）。

`v2.4.0` 未通过 [Linux 发行检查](https://github.com/Audrey-cn/rpe-harness/actions/runs/48959090451)，保留标签供追溯。`v2.4.1` [修复了只读检查导致的 SQLite 锁丢失](https://github.com/Audrey-cn/rpe-harness/pull/4)，并加入[双进程回归测试](tests/test_review_execution_selection.py#L20-L53)。

```bash
python -m pip install https://github.com/Audrey-cn/rpe-harness/releases/download/v2.4.1/rpe_harness-2.4.1-py3-none-any.whl
rpe-harness host capabilities
```

确认返回的 JSON 中有 `"version": "2.4.1"`，并查看 `contract_readiness`。跟着[本地 JSON 示例](docs/host-selected-delivery.zh-CN.md#试用-cli)完成提案、审批和验收，无需模型密钥。压缩后应保留编号 `"0041"` 和数值 `1.00e+2`。

如需从源码开发，在独立环境中执行以下命令。

```bash
git clone https://github.com/Audrey-cn/rpe-harness.git
cd rpe-harness
python -m venv .venv
# macOS/Linux: source .venv/bin/activate  |  Windows: .venv\Scripts\activate
pip install -e ".[dev]"
rpe-harness host capabilities
```

运行时只需要声明的两个依赖（`openpyxl`、`cloudpickle`）；可选的 `.[dev]` 额外安装测试与 lint 工具（`pytest`、`pytest-asyncio`、`PyYAML`、`ruff`）。

### 2. 配置支持 `mcpServers` 的客户端

```json
{
  "mcpServers": {
    "rpe-harness": {
      "command": "rpe-harness",
      "args": ["mcp", "--owner", "alice", "--session-id", "dev-1", "--workspace", "/path/to/workspace"]
    }
  }
}
```

**MCP 首次端到端运行。** 先创建 `/path/to/workspace/input.json`，内容为 `{ "name" : [1, 2] }`。然后从 MCP 客户端发送这份完整的 `tools/call`（草案包含 requirements、原文引用与字段映射）：

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "rpe_start_task",
    "arguments": {
      "task": "Normalize input.json to out.json, minify and preserve all values.",
      "draft": {
        "capability": "json.normalize",
        "constraints": [],
        "execution": {"input_path": "input.json", "output_path": "out.json", "style": "minify"},
        "requirements": [
          {"text": "Normalize JSON", "quote": "Normalize", "fields": ["/capability"]},
          {"text": "Read input.json", "quote": "input.json", "fields": ["/execution/input_path"]},
          {"text": "Write out.json", "quote": "out.json", "fields": ["/execution/output_path"]},
          {"text": "Minify", "quote": "minify", "fields": ["/execution/style"]},
          {"text": "No extra constraints", "quote": null, "fields": ["/constraints"]}
        ],
        "unresolved": []
      }
    }
  }
}
```

预期返回 `result.structuredContent.status == "awaiting_confirmation"`，带 `operation_id`、`digest` 与 `generation: 1`；此时 `out.json` 尚不存在。发起前先调用 `rpe_capabilities` 查看 `contract_readiness` 与各能力的 `contract_metadata` / `contract_schemas`（draft 的 `oneOf` 分支）——选项、枚举与默认值应从 capabilities 发现，而不是猜测。

在可信终端中带外审批并执行：

```bash
rpe-harness inbox --db ~/.local/share/rpe-harness/runs.sqlite --owner alice
# 或本地回环 Web 审批台：
rpe-harness inbox --web --db ~/.local/share/rpe-harness/runs.sqlite --owner alice
```

交互式 CLI 需要 TTY；审批执行后会输出 `status`、`artifact`、`verification` 与 `error`，失败时非零退出。加 `--locale en` 可显示英文审阅摘要（仅展示层；规范摘要与 digest 不变）。`inbox --web` 会在可信终端打印一次性配对码：打开 `http://127.0.0.1:18401/`，输入配对码绑定当前浏览器后再审批。Web 审批必须完成该配对交换（HttpOnly 会话 cookie + 每会话 CSRF token）；仅回环地址不构成认证。无 TTY 时使用 `--allow-headless --pairing-file <0600 预置一次性配对码文件>`（或实验性的 `--experimental-token-file`，后者不计入可信人工确认）。成功后查看产物路径：

```bash
rpe-harness host show <operation_id> --owner alice --db ~/.local/share/rpe-harness/runs.sqlite
```

预期 `status: "succeeded"`、`artifact.path` = `/path/to/workspace/out.json`、`verification.passed: true`，文件内容为 `{"name":[1,2]}`。若某步停止，[docs/troubleshooting.md](docs/troubleshooting.md) 按 `needs_context`、`unsupported`、`stale`、`forbidden`、`too_late`、`rejected`、`interrupted` 列出原因、下一步与退出码矩阵。

MCP 侧**仅暴露**只读与起草工具（`rpe_capabilities`、`rpe_start_task`、`rpe_show_task`、`rpe_reconcile_task`）；`confirm/execute/cancel/handoff` 严格留在宿主侧。

**MCP `isError` 约定。** 工具输入/预检失败、owner 不允许以及数据库/运行时错误返回 `result.isError: true`，并在 `structuredContent` 给出结构化字段（`status: "error"` 或 `"needs_context"`、`error_code`、`error`、`missing`、`errors`）。`rpe_start_task` 被接受时即使 `structuredContent.status` 为 `needs_context`、`unsupported` 或 `awaiting_confirmation` 也返回 `isError: false`——业务状态以 `structuredContent.status` 为准。JSON-RPC 协议错误（未知方法或特权工具、非法 `tools/call` 参数、服务器初始化失败）使用 JSON-RPC `error` 对象。插件 entry point 导入失败记录在 `plugin_load_errors`。

### 3. 注册你自己的可验证业务合约（`ContractPlugin` SDK）

```python
from rpe_harness.contract_sdk import ContractPlugin, DEFAULT_REGISTRY

DEFAULT_REGISTRY.register(ContractPlugin(
    capability="acme.redact",
    executor_id="plugin/acme-redact",
    input_formats=("txt",),
    validate_options=lambda opts, raw: {},
    execute=lambda plan, raw: (raw.replace(b"SECRET", b"[REDACTED]"), {}),
    verify=lambda plan, raw, staged: {
        "passed": b"SECRET" not in staged,
        "checks": {"secret_removed": b"SECRET" not in staged},
    },
))
```

也可通过 `pyproject.toml` 的 `[project.entry-points."rpe_harness.contracts"]` 自动发现第三方合约包。

### 4. 从 Python（`HostAPI`）接入

可直接用明确的 CSV 去重或 JSON 排版指令和已选文件创建待确认提案。见[隔离 CLI 示例和 Python 接口](docs/host-selected-delivery.zh-CN.md)。审批和执行仍由宿主分开处理。

```python
from rpe_harness.host_api import HostAPI, TrustedHostAction

api = HostAPI("/path/to/runs.sqlite")
request_payload = {
    "raw": "Normalize input.json to out.json, minify and preserve all values.",
    "draft": {
        "capability": "json.normalize",
        "constraints": [],
        "execution": {"input_path": "input.json", "output_path": "out.json", "style": "minify"},
        "requirements": [
            {"text": "Normalize JSON", "quote": "Normalize", "fields": ["/capability"]},
            {"text": "Read input.json", "quote": "input.json", "fields": ["/execution/input_path"]},
            {"text": "Write out.json", "quote": "out.json", "fields": ["/execution/output_path"]},
            {"text": "Minify", "quote": "minify", "fields": ["/execution/style"]},
            {"text": "No extra constraints", "quote": None, "fields": ["/constraints"]},
        ],
        "unresolved": [],
    },
}

# 1. 模型只起草无权执行的草案（绝不自动确认）
op = api.start_task(request_payload, {
    "host_id": "my-app", "owner": "alice",
    "session_id": "sess-1", "workspace": "/path/to/workspace",
})
assert op["status"] == "awaiting_confirmation", op

# 2. 只有可信宿主的用户确认回调才可构造 TrustedHostAction
receipt = api.confirm_task(
    op["operation_id"], op["digest"],
    TrustedHostAction(owner="alice", operation_id=op["operation_id"],
                      generation=op["generation"], digest=op["digest"], actor="alice"),
)

# 3. 确定性执行 + 独立 Oracle 验真落盘
result = api.execute_task(op["operation_id"], "alice", confirmation_id=receipt["confirmation_id"])
assert result["status"] == "succeeded", result.get("execution_result")
assert result["artifact"]["path"].endswith("out.json")
```

### 5. 从 Node.js / 任意 JS 宿主接入（Claude Code · Codex CLI · 自定义 Agent）

需要 **Node.js >= 20**，以及已安装 `rpe-harness` 的 Python 3.11+ 环境（激活 venv，或传入 `pythonPath` / 设置 `RPE_HARNESS_PYTHON`；默认 Windows 为 `python`、POSIX 为 `python3`）。`modelTools` 暴露与 MCP 相同的四个模型安全工具（`rpe_capabilities`、`rpe_start_task`、`rpe_show_task`、`rpe_reconcile_task`）；`trustedActions` 严格留在宿主侧。桥接外层超时按 `--timeout + 15s` 计算（如 `executeTask({..., timeout: 60})` 允许 75 秒）。

```js
import { createDshRpePlugin } from './integrations/dsh/index.mjs'; // 零依赖 Node.js 参考桥接

const { modelTools, trustedActions } = createDshRpePlugin({
  dbPath: '/path/to/runs.sqlite',
  repoRoot: '/path/to/rpe-harness',
});

// 仅把 `modelTools` 暴露给大模型；`trustedActions` 严格留在宿主侧
const op = await modelTools.rpe_start_task(modelDraft, {
  owner: 'alice', sessionId: 'host-sess-1', workspace: '/path/to/workspace',
});
const conf = await trustedActions.confirmTask({
  operationId: op.operation_id, digest: op.digest,
  generation: op.generation, owner: 'alice', userApproved: true,
});
const res = await trustedActions.executeTask({
  operationId: op.operation_id, owner: 'alice', confirmationId: conf.confirmation_id,
});
```

---

## ⚠ 诚实的当前边界

我们把边界和基准数据写得一样透明：

1. **可执行范围。** 发起提案前先查看 [`contract_readiness`](src/rpe_harness/host_api.py#L24-L56)。目录列出七个合约：默认六个为 `ready`，`xlsx.inspect` 需适配器（adapter-gated，默认安装对它报告 `unsupported` 与 `no_adapter`）。就绪还要求 `platform_requirements` 中的平台与沙箱前提，以及可导出的执行 JSON Schema：非 darwin 主机对 `xlsx.inspect` 报告 `unavailable` / `platform_unsupported`，无法导出 schema 的能力标 `schema_pending`、绝不算 `ready`。配置适配器后请重新检查，仅对标记为 `ready` 的操作发起提案。
2. **三平台隔离边界透明声明。** `sandbox_capabilities()` 按平台报告真实保证。macOS `sandbox-exec` 拒绝 fork，并限制文件系统与网络访问。Linux `bwrap` 隔离文件系统与网络访问，将作业目录与复制的输入只读挂载，仅开放独立暂存目录写入，并在 Harness 包位于解释器前缀挂载范围内时将其遮蔽；`pid_namespace_mode` 在 PID 命名空间回收能包含后代时明确报告 `unshare_pid`，在宿主禁止该命名空间时报告 `fallback_no_pid_namespace`。Linux 候选执行要求内核/AppArmor 支持 `bwrap --unshare-pid`，不可用时关闭失败（`candidate_execution_available=false`，并带原因）。回退命令仍可用于带文件系统/网络限制的诊断，但其进程组清理无法包含更改进程组的后代，绝不用于运行不可信候选。`postflight` 输入/输出读取拒绝符号链接和非常规文件，并执行字节上限。Windows `windows-job-object` 强制执行硬进程内存上限、`ActiveProcessLimit=1` 与进程树 `KILL_ON_JOB_CLOSE` 回收；文件系统与网络沿用宿主 ACL（`host_acl_only`），不是 OS 沙箱。不支持的平台由 `sandbox_backend()` 报告 `unavailable`，候选执行在那里关闭失败。2.6 起进化和资产动词在 Windows 上使用句柄级 no-follow / reparse-point 路径校验运行；其文件系统与网络隔离仍依赖宿主 ACL（`host_acl_only`），不对同 UID 进程提供隔离。固定内置合约在所有平台保持可用。
3. **压力测试范围**：`v2.1.0` 内置可复现的 **120 轮故障注入压力测试**（[`scripts/soak_test.py`](scripts/soak_test.py)，[`receipt`](reports/v2.1.0/soak/README.md)：**120/120 全绿**、0 残留 staging 文件、SQLite `PRAGMA integrity_check == ok`）；面向单机本地内核，不包含多天分布式混沌集群压测。

---

## 📚 延伸文档

| 内容 | 链接 |
| :--- | :--- |
| 英文主首页 | [README.md](README.md) |
| 贡献指南、本地开发与 PR 清单 | [CONTRIBUTING.md](CONTRIBUTING.md) |
| 安全政策与披露 | [SECURITY.md](SECURITY.md) |
| 发布说明索引 | [CHANGELOG.md](CHANGELOG.md) · [docs/releases/2.4.1.zh-CN.md](docs/releases/2.4.1.zh-CN.md) |
| 证据策略（append-only） | [reports/EVIDENCE_POLICY.md](reports/EVIDENCE_POLICY.md) |
| 历史报告归档索引（路径 → 归档位置与 SHA-256） | [reports/ARCHIVE_INDEX.md](reports/ARCHIVE_INDEX.md) |
| 架构设计记录（1.6，历史，[ZH]） | [docs/architecture.md](docs/architecture.md) |
| 本地 JSON 原文与已选文件交付示例（[ZH]） | [docs/host-selected-delivery.zh-CN.md](docs/host-selected-delivery.zh-CN.md) · [English](docs/host-selected-delivery.md) |
| 故障排查：状态码、退出码与恢复（[ZH]） | [docs/troubleshooting.md](docs/troubleshooting.md) |
| 能力目录与寻址（研究预览，[ZH]） | [docs/capability-addressing.zh-CN.md](docs/capability-addressing.zh-CN.md) · [English](docs/capability-addressing.md) |
| MCSI 规范（研究预览，[ZH]） | [docs/mcsi-spec.md](docs/mcsi-spec.md) |
| 阿卡夏（Progenitor）资产融合设计（[ZH]） | [docs/fusion.md](docs/fusion.md) |
| 历史计划与规格（归档，[ZH]） | [docs/superpowers/README.md](docs/superpowers/README.md) |
| Hermes 原生插件接入 | [integrations/hermes/README.zh-CN.md](integrations/hermes/README.zh-CN.md) · [English](integrations/hermes/README.md) |
| Node.js 通用宿主桥接参考与端到端测试 | [integrations/dsh/README.md](integrations/dsh/README.md) |
| 五大家族真实 C3 对照报告（[ZH]） | [reports/v1.18.0/c3-multimodel-comparison/README.md](reports/v1.18.0/c3-multimodel-comparison/README.md) |
| `v1.15.3` 真实 Hermes XLSX 实测报告（[ZH]） | [reports/v1.15.3/1.15.3兼容与复验.md](reports/v1.15.3/1.15.3兼容与复验.md) |
| 许可证 | [MITNC-1.0](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md) |

我支持开放研究，反对 [Anthropic 的这项计划](https://www.anthropic.com/news/expanding-safeguards-ai-research)。它将从下一款公开发布的 Opus 开始，限制用户借助模型开展大语言模型预训练研究，同时豁免内部研究模型。

原创部分按 [MITNC-1.0](LICENSE) 公开源码，适用范围见下文。该许可不符合 [OSI 开源定义](https://opensource.org/osd)。根据第 2(c) 条，独立用户可以为自己与 Anthropic 无关的用途自选工具。第 2 条仍然适用，包括不得在明知对方属于排除对象的情况下向其提供本作品。详见[适用范围与例外](THIRD_PARTY_NOTICES.md)及[此前的 MIT 许可](https://github.com/Audrey-cn/rpe-harness/blob/ef270c5c0bae4eb6e4b4989678525ac8383dd655/LICENSE)。

---

## 🤝 开放协作：欢迎 Fork、提 Issue 与 PR

**用三行 CSV 开始第一次贡献。** 仓库名和单号本身都可能含逗号，拼起来一样，能当成同一张单吗？用 Python 3.11+ [离线跑一次预览](CONTRIBUTING.md#first-pr)，或[查看开放的入门任务](https://github.com/Audrey-cn/rpe-harness/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)。无需模型或账号。

本项目保持开放心态，非常欢迎各位开发者 **Fork 二次开发、提 Issue 交流或提交 Pull Request**！无论你是想扩展自己的 `ContractPlugin`、适配更多编程 Agent 宿主、反馈边界问题，还是贡献代码与文档，都非常欢迎：

- **欢迎 Fork** —— 请按各文件适用的许可改造和集成，保留相关声明。
- **欢迎提 [Issue](https://github.com/Audrey-cn/rpe-harness/issues)** —— Bug 反馈、新合约需求、实测对照数据与使用疑问都会认真阅读。
- **欢迎提 [PR](https://github.com/Audrey-cn/rpe-harness/pulls)** —— 从一行修复、文档优化到新带 Oracle 的业务合约，统统欢迎！

### 按用户意图限定 MCP 工具

可信宿主可为每轮对话单独启动 `rpe mcp`，通过 `--proposal-scope` 指定范围。
先确认宿主能力中包含 `scoped_json_v1`。在加入外部上下文之前，根据用户选定的内容计算摘要，
不要接收模型指定的范围。摘要统一使用 UTF-8 字节的 SHA-256 小写十六进制值。

| 范围 | 可用操作 |
| --- | --- |
| `preview` | 仅查询内置能力，不加载 SQLite 技能目录。 |
| `read-<摘要>` | 对完整输入文件名计算摘要。仅开放 `rpe_preview_json`，以 `untrusted_json` 返回最多 8192 字节的 UTF-8 JSON 原文。 |
| `copy-<摘要>` | 对紧凑 JSON 数组 `[task,input_path,output_path,style]` 计算摘要，保留 Unicode 原文，分隔符后不加空格。仅允许 `rpe_start_task` 提交对应的副本提案。 |
| `<摘要>` | 对完整命令 `[RPE] pretty input.json output.json` 或其 `minify` 形式计算摘要。允许查询能力、提交完全匹配的 `json.normalize` 提案，约束与待澄清项均须为空。 |

创建副本时，源文件和目标文件须在工作区根目录且文件名不同。两种预览都不打开任务账本，
文件内容只能作为不可信数据处理。摘要仅用于核对范围，审核、确认与执行仍由宿主分别完成。
省略此参数保留常规工具集。
