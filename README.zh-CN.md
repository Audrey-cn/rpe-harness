<div align="center">

<img src="docs/banner.svg" alt="RPE-Harness — 面向编程 Agent 的本地优先可验证执行内核" width="100%">

<br />

[![CI](https://github.com/Audrey-cn/rpe-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/Audrey-cn/rpe-harness/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/Audrey-cn/rpe-harness)](https://github.com/Audrey-cn/rpe-harness/releases/latest)

[`v2.4.1`](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1) · `Linux (bwrap) / macOS (seatbelt) / Windows (Job Object)` · `Stdio MCP + 本地审批台` · `7 大内置合约 + 插件 SDK` · `MIT 许可证`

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

**RPE-Harness** 在本机执行编程 Agent 提出的文件操作。它使用一个 SQLite 账本和两个直接依赖（`openpyxl`、`cloudpickle`），无需常驻服务。

- **💰 让模型给出规则，本机处理数据。** 例如 CSV 去重时，模型只需给出键列，执行器逐行处理文件。实际 Token 用量取决于任务和接入方式，见[五组历史记录](reports/v2.3.2/long-horizon-benchmark/README.md)。
- **⚡ 核对交付结果。** 发布前按合约检查输出，例如 CSV 编号 `0041` 的前导零和 JSON 数值 `1.0` 的写法。业务规则本身仍需复核。
- **🎯 先审阅，再执行。** 宿主用 `HostAPI` 将确认绑定到提案版本和摘要。参数变更后需要重新确认。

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
| **零依赖 Stdio MCP + 本地审批台** | [`mcp_server.py`](src/rpe_harness/mcp_server.py) · [`inbox.py`](src/rpe_harness/inbox.py) | `rpe-harness mcp` 纯标准库 JSON-RPC 2.0 接入 **Claude Code、Codex CLI、Cursor 与 Hermes**（仅暴露模型安全工具）；配套 `rpe-harness inbox`（终端一键审批）与 `rpe-harness inbox --web`（仅回环绑定 + CSRF 校验的暗色单页 Web 审批台），打通人机确认最后一公里。 |
| **声明式合约插件 SDK (`rpe.contract/v1`)** | [`contract_sdk.py`](src/rpe_harness/contract_sdk.py) · [`dev_contracts.py`](src/rpe_harness/dev_contracts.py) · [`proposal_worker.py`](src/rpe_harness/proposal_worker.py) | 内置目录列出 7 个合约。默认安装可执行 CSV 去重与过滤、JSON 格式化与修改、环境文件修改和 SQLite 导出。使用 `xlsx.inspect` 需要适配器。可通过 `entry_points` 注册自定义合约。 |
| **C2 · 窄授权来源补取** | [`source_resolver.py`](src/rpe_harness/source_resolver.py) | 只读取授权来源中的指定字段。遇到缺失、冲突、过期或权限不足时，在本机返回状态，无需调用模型。 |
| **C4 · 宿主无关任务门面** | [`host_api.py`](src/rpe_harness/host_api.py) · [`operations.py`](src/rpe_harness/operations.py) · [`host_cli.py`](src/rpe_harness/host_cli.py) | 7 个标准方法（`start / show / confirm / execute / cancel / reconcile / handoff`）+ 薄 JSON CLI（`rpe-harness host ...`）；不导入任何 Agent 循环，复用同一 SQLite 账本。 |
| **C4 · 原子取消 vs 发布竞态** | [`storage.py`](src/rpe_harness/storage.py) · [`server.py`](src/rpe_harness/server.py) · [`file_lock.py`](src/rpe_harness/file_lock.py) | 幂等 CLI（`runs cancel`）与回环 HTTP（`POST /runs/<id>/cancel`）；立即围栏发布，已进入发布则如实返回 `too_late`；内置 `fcntl`（POSIX）+ `msvcrt`（Windows）跨平台文件锁。 |
| **通用宿主薄适配层** | [`integrations/dsh/`](integrations/dsh/) · [`integrations/hermes/`](integrations/hermes/) | 零依赖 Node.js ESM 与 Python 薄桥接（通过 `execFile` 对接 `rpe-harness host`），可快速适配 **Claude Code、Codex CLI、Hermes 或任意自定义宿主**；跨宿主交接强制废止原确认。 |
| **三平台原生隔离与签名资产** | [`evolution/sandbox.py`](src/rpe_harness/evolution/sandbox.py) · [`assets/`](src/rpe_harness/assets/) | 覆盖三平台原生隔离后端：macOS `sandbox-exec`、Linux `bwrap`（`--unshare-pid` + 只读输入挂载）与 Windows 原生 **Win32 Job Object**（纯 `ctypes` 挂起绑定 + 硬内存上限 + `ActiveProcessLimit=1` + 进程树随句柄销毁），通过 `sandbox_capabilities()` 诚实声明每平台边界，配合 SHA-256 / RSA-SHA256 资产签名验真。 |
| **两轮独立红队安全硬化（`v2.3.1–v2.3.2`）** | [`tests/test_v231_hardening.py`](tests/test_v231_hardening.py) · [`tests/test_v232_hardening.py`](tests/test_v232_hardening.py) | 经两轮独立只读红队审计并补齐 **264 项专项硬化回归测试**：`server.py` 与 `inbox.py` 全量防 DNS 重绑定（回环 `Host`/端口与同源 `Origin` 校验）及防点击劫持头（`frame-ancestors 'none'`）、沙箱有界 `read_regular_file` 防 FIFO/软链逃逸、SQLite 冻结快照 + `set_progress_handler` 递归步数熔断、MCP stdio 非法 UTF-8 与深层嵌套容错。 |

---

## ⚖ 竞品对比

| 维度 | **LangGraph** | **Temporal / Trigger.dev** | **PydanticAI / TrueForge** | **RPE-Harness（本项目）** |
| :--- | :--- | :--- | :--- | :--- |
| **核心定位** | 通用多 Agent 状态图编排 | 云原生持久化分布式工作流 | 类型安全 Agent 运行时 | **本地优先、可验证执行与审批内核** |
| **运行依赖** | 重框架生态 + Checkpointer | 需 Temporal 集群 / 云服务 | SDK + 外部沙箱/可观测平台 | **零常驻服务 · 单 SQLite · 仅 2 个依赖（`openpyxl`, `cloudpickle`）** |
| **HITL 审批粒度** | 节点级 `interrupt()` | Workflow 级 Waitpoint | 工具级审批 | **宿主独占 `TrustedHostAction` + `proposal digest` + 跨宿主自动失效** |
| **结果验收方式** | 用户自写校验节点 | 业务代码 | Schema + LLM-as-a-judge | **强制独立确定性 Oracle 复算 + 独占原子无覆盖发布** |
| **跨平台验证** | Python / JS | 云端 / Docker | Python / TS | **Linux · macOS · Windows 三平台 CI（Python + Node.js 通用适配）** |

---

## 📊 五组历史测试

2026-11-27 的[小文件测试](reports/v1.18.0/c3-multimodel-comparison/README.md)包含两项文件处理和两项边界检查。五组运行中，两条路径均通过 20/20 项检查。下表列出各次运行的用量。

| 模型 | 接入形态 | RPE 通过率 | 原生通过率 | RPE 用量 | 原生用量 | 降幅 |
| :--- | :--- | :---: | :---: | ---: | ---: | ---: |
| **`mimo-v2.6-pro`**（Xiaomi） | 原始 API | **4/4** | 4/4 | **309 tok** | 869 tok | **−64.4%** |
| **`deepseek-chat`**（DeepSeek） | 原始 API | **4/4** | 4/4 | **219 tok** | 541 tok | **−59.5%** |
| **`qwen4-max`**（Alibaba 千问） | 原始 API | **4/4** | 4/4 | **362 tok** | 885 tok | **−59.1%** |
| **`gpt-6.1-sol`**（OpenAI） | `codex-cli` Agent 外壳 | **4/4** | 4/4 | **28,156 tok** | 88,086 tok | **−68.0%** |
| **`Gemini`**（Google） | Antigravity 子代理 | **4/4** | 4/4 | **159 chars** *(仅 2 次调用)* | 203 chars *(4 次调用)* | **−21.7% 字符** *(底层 token 未暴露)* |

### `v2.3.2` 历史测试 · 七步对照与三项额外检查

2026-11-27 的五组测试覆盖 SQLite 导出、CSV 去重与过滤、JSON 修改与压缩、环境文件修改和来源冲突检查。按各自的判定规则，七项共同步骤中，直出通过 **24/35**，RPE 通过 **35/35**。模型名链接到原始记录。

| 模型与入口 | 直出通过 | RPE 通过 | 直出未通过的步骤 | 直出用量 → RPE 用量 | 降幅 |
| :--- | ---: | ---: | :--- | ---: | ---: |
| [Qwen4 Max · API](reports/v2.3.2/long-horizon-benchmark/results.json) | 5/7 | 7/7 | CSV 去重、过滤 | 35,209 → 709 Token | 98.0% |
| [MiMo v2.6 Pro · API](reports/v2.3.2/long-horizon-benchmark/results-mimo-v2.6-pro.json) | 4/7 | 7/7 | CSV 去重、过滤、环境文件修改 | 33,819 → 727 Token | 97.9% |
| [DeepSeek Chat · API](reports/v2.3.2/long-horizon-benchmark/results-deepseek-chat.json) | 5/7 | 7/7 | CSV 去重、过滤 | 23,119 → 494 Token | 97.9% |
| [gpt-6.1-sol · Codex CLI](reports/v2.3.2/long-horizon-benchmark/results-gpt-6.1-sol.json) | 5/7 | 7/7 | CSV 去重、环境文件修改 | 112,981 → 75,232 Token | 33.4% |
| [Gemini · Antigravity](reports/v2.3.2/long-horizon-benchmark/results-gemini.json) | 5/7 | 7/7 | CSV 去重、过滤 | 22,482 → 632 输出字符 | 97.2% |

**如何读表。** [当时的脚本](https://github.com/Audrey-cn/rpe-harness/blob/b8719731151d5d581fc8d846cdf1f2ae015be516/scripts/long_horizon_benchmark.py)用 RPE 文件核对部分直出结果，两条路径的提示与判定标准不同。RPE 在 JSON 压缩和冲突检查时无需调用模型。Codex CLI 的统计包含启动提示和工具定义，Gemini 仅提供输出字符数。每行只能按该次运行理解，无法据此预测日常成本或独立准确率。

**另计的三项检查。** 仅 RPE 测试了破坏性 SQL 拦截、过期确认与取消、MCP 与本地审批台联动，共通过 **15/15**。历史耗时比较包含这三步。[完整报告与勘误](reports/v2.3.2/long-horizon-benchmark/README.md)保留原始耗时并解释与[新版评分脚本](https://github.com/Audrey-cn/rpe-harness/blob/db60cffb6fbe48f69d8e85e884440083eb441914/scripts/long_horizon_benchmark.py#L597-L620)的区别。

---

## 🚀 快速上手

### 1. 安装（Linux / macOS / Windows 通用）

使用 Python 3.11 或更高版本，在虚拟环境中安装 [`v2.4.1` 正式版](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1)。升级前请阅读[备份与回退说明](docs/releases/2.4.1.md)，回退至原发行版 `v2.3.2` 需使用升级前快照。

`v2.4.0` 未通过 [Linux 发行检查](https://github.com/Audrey-cn/rpe-harness/actions/runs/48959090451)，保留标签供追溯。`v2.4.1` [修复了只读检查导致的 SQLite 锁丢失](https://github.com/Audrey-cn/rpe-harness/pull/4)，并加入[双进程回归测试](tests/test_review_execution_selection.py#L20-L53)。

```bash
python -m pip install https://github.com/Audrey-cn/rpe-harness/releases/download/v2.4.1/rpe_harness-2.4.1-py3-none-any.whl
rpe-harness host capabilities
```

确认返回的 JSON 中有 `"version": "2.4.1"`，并查看 `contract_readiness`。跟着[本地 JSON 示例](docs/host-selected-delivery.md#试用-cli)完成提案、审批和验收，无需模型密钥。压缩后应保留编号 `"0041"` 和数值 `1.00e+2`。

如需从源码开发，在独立环境中执行以下命令。

```bash
git clone https://github.com/Audrey-cn/rpe-harness.git
cd rpe-harness
python -m venv .venv
# macOS/Linux: source .venv/bin/activate  |  Windows: .venv\Scripts\activate
pip install -e ".[dev]"
rpe-harness host capabilities
```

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

> MCP 侧**仅暴露**只读与起草工具（`rpe_capabilities`、`rpe_start_task`、`rpe_show_task`、`rpe_reconcile_task`）；模型提单后，在宿主侧一键审批执行：
> ```bash
> rpe-harness inbox          # 终端交互式审批队列
> rpe-harness inbox --web    # 本地回环 Web 审批台（http://127.0.0.1:18401/）
> ```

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

可直接用明确的 CSV 去重或 JSON 排版指令和已选文件创建待确认提案。见[隔离 CLI 示例和 Python 接口](docs/host-selected-delivery.md)。审批和执行仍由宿主分开处理。

```python
from rpe_harness.host_api import HostAPI, TrustedHostAction

api = HostAPI("/path/to/runs.sqlite")

# 1. 模型只起草无权执行的草案（绝不自动确认）
op = api.start_task(request_payload, {
    "host_id": "my-app", "owner": "alice",
    "session_id": "sess-1", "workspace": "/path/to/workspace",
})

# 2. 只有可信宿主的用户确认回调才可构造 TrustedHostAction
receipt = api.confirm_task(
    op["operation_id"], op["digest"],
    TrustedHostAction(owner="alice", operation_id=op["operation_id"],
                      generation=op["generation"], digest=op["digest"], actor="alice"),
)

# 3. 确定性执行 + 独立 Oracle 验真落盘
result = api.execute_task(op["operation_id"], "alice", confirmation_id=receipt["confirmation_id"])
```

### 5. 从 Node.js / 任意 JS 宿主接入（Claude Code · Codex CLI · 自定义 Agent）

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

1. **可执行范围**　查看 [`contract_readiness`](src/rpe_harness/host_api.py#L24-L56) 中每一项的状态。默认安装的 `xlsx.inspect` 显示 `unsupported` 和 `no_adapter`。接入适配器后重新检查，仅对 `ready` 的操作发起提案。
2. **三平台隔离边界透明声明**：`sandbox_capabilities()` 按平台诚实汇报真实能力——macOS `sandbox-exec` 与 Linux `bwrap` 提供进程 + 文件系统 + 网络隔离；Windows `windows-job-object` 提供硬内存上限、`ActiveProcessLimit=1` 与进程树 `KILL_ON_JOB_CLOSE` 回收（文件系统与网络沿用宿主 ACL，如实声明、绝不伪造）。
3. **压力测试范围**：`v2.1.0` 内置可复现的 **120 轮故障注入压力测试**（[`scripts/soak_test.py`](scripts/soak_test.py)，[`实测回执`](reports/v2.1.0/soak/README.md)：**120/120 全绿**、0 残留 staging 文件、SQLite `PRAGMA integrity_check == ok`）；面向单机本地内核，不包含多天分布式混沌集群压测。

---

## 📚 延伸文档

| 内容 | 链接 |
| :--- | :--- |
| 英文主首页 | [README.md](README.md) |
| 阿卡夏（Progenitor）资产融合设计 | [docs/fusion.md](docs/fusion.md) |
| Node.js 通用宿主桥接参考与端到端测试 | [integrations/dsh/README.md](integrations/dsh/README.md) |
| 五大家族真实 C3 对照报告 | [reports/v1.18.0/c3-multimodel-comparison/README.md](reports/v1.18.0/c3-multimodel-comparison/README.md) |
| `v1.15.3` 真实 Hermes XLSX 实测报告 | [reports/v1.15.3/1.15.3兼容与复验.md](reports/v1.15.3/1.15.3兼容与复验.md) |
| 许可证 | [MIT](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md) |

---

## 🤝 开放协作：欢迎 Fork、提 Issue 与 PR

本项目保持开放心态，非常欢迎各位开发者 **Fork 二次开发、提 Issue 交流或提交 Pull Request**！无论你是想扩展自己的 `ContractPlugin`、适配更多编程 Agent 宿主、反馈边界问题，还是贡献代码与文档，都非常欢迎：

- **欢迎 Fork** —— 在 MIT 协议下自由改造、扩展或嵌入到你自己的工作流中。
- **欢迎提 [Issue](https://github.com/Audrey-cn/rpe-harness/issues)** —— Bug 反馈、新合约需求、实测对照数据与使用疑问都会认真阅读。
- **欢迎提 [PR](https://github.com/Audrey-cn/rpe-harness/pulls)** —— 从一行修复、文档优化到新带 Oracle 的业务合约，统统欢迎！
