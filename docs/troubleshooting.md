# 故障排查：状态码、退出码与恢复

> **[ZH] 中文文档。** 本文暂未提供英文版；完整英文入口见 [README](../README.md)。

本页对应当前 `rpe-harness`（2.5 开发线）的错误契约。所有状态码都可由 `rpe-harness host show <operation_id> --owner <owner> --db <path>` 或 MCP `rpe_show_task` 的 `structuredContent.status` 观察到；`proposal.missing` / `proposal.errors` 给出具体缺失字段与原因。

## 正常状态（无需处理）

| 状态 | 含义 |
| :--- | :--- |
| `awaiting_confirmation` | 提案已冻结并等待可信宿主审批；尚未产生任何输出文件。 |
| `confirmed` | 已记录绑定 generation + digest 的确认回执，尚未执行。 |
| `succeeded` | 执行完成，独立 Oracle 验收通过并原子发布；检查 `artifact.path`、`artifact.sha256`、`verification.passed == true`。 |
| `cancelled` | 操作在发布前被取消，或通过 `inbox` 拒绝；无产物。 |

## 退出码矩阵

`rpe-harness host ...` 子命令（`start/show/confirm/execute/cancel/reconcile/handoff`）统一遵循：

| 退出码 | 状态 | 说明 |
| ---: | :--- | :--- |
| `0` | `awaiting_confirmation`、`confirmed`、`succeeded`、`cancelled`（`cancel`/`show`/`reconcile`）、`capabilities` | 成功或只读查询成功。 |
| `1` | `failed`、`interrupted`、`unverified`，或 `passed: false` | 执行或验收失败。 |
| `2` | `forbidden`、`stale`、`conflict`、`revoked`、`unsupported`、`rejected`、`too_late`、`error` | 策略/身份/状态拒绝，或结构化错误（含 CLI 的 `invalid_request`、`database_error`、`runtime_error`）。 |
| `3` | `needs_context`（以及旧 `run` 入口的 `received`/`running`） | 缺少字段/澄清，需补全后重试。 |

其他入口：

- `rpe-harness` 顶层命令在捕获 `sqlite3.Error` / `RuntimeError` 时输出一行结构化 JSON（`{"status":"error","error_code":"database_error"|"runtime_error","error":"..."}`）并以 `2` 退出，不再打印 traceback。
- `rpe-harness mcp` 初始化失败（例如数据库不可打开）向 stdout 输出 JSON-RPC `error`（`code: -32603`，`data.error_code` 同上）并以 `1` 退出。
- `rpe-harness inbox` 交互式审批失败时打印 `status`、`artifact`、`verification`、`error` 并以非零退出（策略拒绝为 `2`，其他失败为 `1`）。

## 状态码与处理

| 状态 | 典型原因 | 下一步 | 需要新提案？ |
| :--- | :--- | :--- | :--- |
| `needs_context` | 缺少 `execution.*` 必填字段、requirements/quote/fields 映射不完整、`unresolved` 非空、输入文件不存在、`verified_upstream_artifact` 缺失、插件选项缺失。 | 查看 `missing` 与 `errors`；按 `rpe_capabilities` 的 `contract_metadata` / `contract_schemas` 补齐字段、把 `unresolved` 清空或先向用户澄清。 | **是**（修正后提交新操作；旧提案不可原地修改）。 |
| `unsupported` | 未注册能力、约束/选项组合不支持、input_format 不匹配、`xlsx.inspect` 无受信任适配器、平台或沙箱前提不满足（`platform_unsupported` / `sandbox_unavailable`）、schema 未导出（`schema_pending`）。 | 先查 `contract_readiness`，只对 `status: "ready"` 的能力提案；非 darwin 主机不要使用 `xlsx.inspect`；检查 `plugin_load_errors`。 | **是**（换用就绪能力或修正约束/选项后新建提案）。 |
| `stale` | 确认时 digest 或 generation 与当前操作不一致；提案/确认后输入文件、目录绑定或目录快照发生变化；旧确认已被消费或用于已提升 generation 的旧摘要。 | 重新 `show` 获取当前 `operation_id` / `generation` / `digest` 并重新审阅；若输入文件已变，恢复原字节或基于新文件重新提案。 | **条件**：仅 generation/摘要过期且内容未变 → 无需新提案，重新确认当前摘要；源文件或目录已变 → **是**。 |
| `forbidden` | owner/session 不匹配、操作不存在（不泄露他人操作）、`host confirm` 缺少 `--trusted-action`（`error_code: "trusted_action_required"`）、handoff 来源未重新授权或已撤销、执行使用了不匹配的 `confirmation_id`。 | 核对 `--owner`（必须是创建操作的可信宿主 owner）与会话；确认只能由可信宿主审批回调或 `rpe-harness inbox` 构造。`host confirm` 需显式 `--trusted-action`。 | **否**（身份/凭据正确时可继续同一操作）。 |
| `too_late` | 试图取消已进入执行或发布阶段的任务；或发布已开始，取消围栏拒绝。 | 不要重试取消；用 `host show` / `reconcile` 查看终态与产物；若需要不同结果，使用新的输出路径。 | **是**（针对新目标/新输出路径；旧操作不可重放）。 |
| `rejected` | 输入/参数校验失败（如 CSV/XLSX/JSON 格式错误、破坏性 SQL、路径穿越/软链、执行选择版本在确认后变化 `execution_selection_changed`、目录/绑定变化 `capability_catalog_changed`）。 | 阅读 `errors` / `error.code` / `execution_result.error`；不会发布产物。修正输入或选择后重新审阅。 | **是**（修正输入或参数后新建提案）。 |
| `interrupted` | 执行进程/owner 在写入可验证终态前退出；恢复尝试未完成；租约失效。 | 运行 `rpe-harness host reconcile <operation_id> --owner <owner> --db <path>` 查看 `allowed_recovery_actions`、`cleanup_state`；如允许 `recover_run`，用既有恢复入口处理；不要假设成功。 | **条件**：`allowed_recovery_actions` 含 `recover_run` 且输入未变 → 走恢复；否则 **是**（新输出路径）。 |

> `interrupted` / 未知终态永远不视为成功，也不会被静默重放为第二次发布。

## 数据库、锁与只读检查

- 坏库、目录不可写、SQLITE_BUSY/LOCKED 等 `sqlite3.Error` 会被转成结构化错误（`error_code: "database_error"`），退出码非零，无 traceback。
- 升级、回退或怀疑数据库损坏前，先做只读诊断与快照（可靠性子命令由 2.5 并行线提供）：
  - `rpe-harness doctor --db <path>`：只读 `integrity_check`、`user_version`、残留租约/暂存。
  - `rpe-harness snapshot --db <path> --out <path>`：写锁内 `integrity_check` + SQLite Backup API + 哈希/版本记录。
- 回退二进制前必须保留升级前快照；旧版可能无法读取新版审批摘要，也不识别新版创建的任务。

## 审批台（inbox）与配对认证

- `rpe-harness inbox --db <path> --owner <owner>`：需要 TTY 的交互式终端审批；审批后输出 `status`、`artifact`、`verification`、`error`。
- `rpe-harness inbox --web --db <path> --owner <owner>`：只在可信终端打印一次性配对码；浏览器打开 `http://127.0.0.1:18401/` 输入配对码后才获得 HttpOnly 会话 cookie 与每会话 CSRF token。仅回环地址、仅 cookie 或仅 CSRF 都不足以审批。
- 无 TTY 的运维模式必须显式 `--allow-headless`，并提供 `--pairing-file <0600 文件>`（预置短 TTL 一次性配对码）；否则拒绝启动（退出码 `2`）。`--experimental-token-file` 仅用于实验，不计入可信人工确认（结果带 `trusted_human_confirmation: false`）。
- 页面提示 “pairing required”、401/403：配对码错误/过期/已用尽或缺少 CSRF；重新在终端生成配对码。
- 审阅摘要语言：`inbox --locale zh|en` 或调用 `render_review(document, locale='en')` 只改变展示；持久化的规范摘要、`proposal_id` 与确认 digest 不随 locale 变化。

## MCP `isError` 约定

- 工具输入/预检失败、owner 不允许（`rpe_show_task` / `rpe_reconcile_task` 返回 `forbidden`）、数据库/运行时错误：`result.isError: true`，`structuredContent` 为结构化错误（`status: "error"` 或 `"needs_context"`、`error_code`、`error`、`missing`、`errors`）。
- 被接受的 `rpe_start_task` 调用：`result.isError: false`，即使 `structuredContent.status` 是 `needs_context`、`unsupported` 或 `awaiting_confirmation`；业务状态以 `structuredContent.status` 为准。
- JSON-RPC 协议层错误使用 `error` 对象：未知方法或特权工具 `-32601`、参数错误 `-32602`、解析错误 `-32700`、初始化/内部错误 `-32603`（`data.error_code` 为 `database_error` / `runtime_error` / `invalid_request`）。
- `rpe_capabilities` 返回 `contract_readiness`、`contract_metadata`（`description/input_formats/required_execution/execution_fields/option_keys/constraints/contract_version/platform_requirements`）、`contract_schemas` 与 `plugin_load_errors`；插件 entry point 导入失败不再被静默吞掉。
