# RPE-Harness 后续优化方向实施 TODO（2.5 → 2.6 → 3.0）

**来源**：[多角色质量审查与后续优化方向设计稿](多角色质量审查与后续优化方向设计稿.md)  
**基线**：`a468b7c49` / `v2.4.1` ｜ **制定日期**：2026-12-16 ｜ **状态**：Wave 1–3 与 D6b-05/D6b-06 已合入 `main`；D4-06 Windows A 支与 D8-01 MCSI 纪律已实施并完成本地/Windows 实机/WSL Linux 验证，随后以官方身份合并并推送至上游 `origin/main`（见 [验收跟进报告](../acceptance-2026-12-16/FOLLOWUP-2026-12-16.md)）；本地/远端仅保留 `main`；D8 LLM 实验运行、外部发布、外部作者样本与 GitHub Actions 实际运行结果仍未验证

---

## 0. 使用约定

- **状态图例**：`[ ]` 待办 · `[~]` 进行中 · `[x]` 已完成（有可复验证据）· `[!]` 阻塞。
- **编号**：`D<工作流>-<序号>` 是本文件的实施任务；`C-xx` 指向设计稿附录 A 已验证发现台账；`Qx` 指向设计稿 §4.6 开放问题。
- **单一事实源**：本文件是进度与范围的共享台账。并行会话**不修改本文件**；交付时在最终报告列出「任务 ID → 状态 → 验证命令与结果 → 提交哈希」，由主线统一回写。
- **并行规则**：
  1. 每条线在独立 git worktree / 分支上从同一基线开工，只改「文件域」内文件；需要跨域改动时在报告中列出，不直接改对方文件。
  2. 先写失败测试（或先给出 fail-before 证据），再改实现；交付必须给出 pass-after 结果。
  3. 只读环境无法覆盖的验收（Windows/Linux 实机、真实发布）明确标为「未验证」，不得写成已完成。
- **硬约束（不得违背）**：执行权限只来自不可变计划/契约/独立验收/可信宿主构造的批准；`confirm/execute/cancel/handoff` 不进 MCP/模型侧；校验失败关闭；未知状态不为成功；不新增常驻守护进程或新数据库（D2 允许最小 spool 文件协议）；不把同 UID 任意代码当作已隔离；不降低已声明的诚实限制。
- **提交规范**：conventional commit（`feat|fix|docs|test|ci|chore(<scope>): ...`），单主题提交，不夹带其他工作流改动；不 push、不改写历史。

---

## 1. 决策基线（Q1–Q8）

用户已确认「按照报告方向推进」，因此采用设计稿 §4.6 的**建议默认值**作为 2.5/2.6 工作假设。下列动作属于外部或破坏性变更，执行前仍须再次确认：

| # | 决策 | 采用值 | 备注 |
| :--- | :--- | :--- | :--- |
| Q1 | 对外叙事 | 「本地可验证执行与审批内核」，能力寻址/MCSI 标研究预览，3.0 由实验决定 | 已按默认 |
| Q2 | 安装渠道 | 按 TestPyPI→PyPI(OIDC) 准备并接入工作流；**实际向 PyPI/TestPyPI 发布前需再次确认并配置凭证**；DSH 明标 reference bridge，不发 npm | 外部写操作需确认 |
| Q3 | experiments/integrations 移出 wheel | 2.6 保留私有子包 + 禁止新增外部引用；2.7/3.0 移除；适配器优先 package data + `importlib.resources` | |
| Q4 | Windows evolution/assets | 2.5 按 B 支 fail-closed 声明；2.6 采用 A 支：句柄级路径校验/有界轮询锁/junction 拒绝/实机与 CI 列表（2026-12-16 推进实施） | 已实施，D4-06 完成 |
| Q5 | Python 最低版本 | `>=3.11`，矩阵 3.11–3.14；C-16 用兼容 3.11 的实现（或 `>=3.12` + `Path.is_junction` + 句柄校验） | D6a 执行 |
| Q6 | reports 历史证据/旧 wheel 迁出 | 允许，保留索引与被引用报告；**实际迁移/删除历史文件前再次确认** | D6b 执行 |
| Q7a | 威胁模型 | 同 UID shell 视为默认；全模式 fail-closed；0600 token 仅 experimental、非 trusted human confirmation、不计通过 | D2 执行 |
| Q7b | 隔离投入 | 2.5 B 支 fail-closed + 文档推荐独立 OS 用户拓扑；2.6 再定 A 支 | |
| Q7c | D8 预算上限与时间盒 | 建议 4 周 timebox、预登记硬上限 340 会话（B2 双重复 460）；**D8-01 已提前实施；未批准启动 LLM 实验，不运行** | 运行待批准（见 [Q7C-DECISION.md](../preregistration-2026-12-16/Q7C-DECISION.md)） |
| Q8 | 冻结扩张 | 2.5–2.6 冻结新宿主/红队/签名机制/xlsx 正则扩张 | 已按默认 |

---

## 2. 工作流总览

| 工作流 | 阶段 / 优先级 | 粗估（人日） | 依赖 | 覆盖的已验证发现 |
| :--- | :--- | ---: | :--- | :--- |
| D1 定位统一与「声明=实现」 | 2.5 / P0 | 2–3 | Q1 | C-09, C-10, C-50, C-51, C-56, C-67, C-68, C-69 |
| D2 信任边界 fail-closed | 2.5 / P0 | 6–10 | D1（文档口径）, D6a（CI） | C-11, C-12, C-14, C-15, C-17, C-18 |
| D3 首次成功路径 | 2.5 / P0 | 7–11 | D1, D2, Q2, D6a | C-04, C-38, C-39, C-40, C-41, C-42, C-43, C-44, C-45, C-46, C-47, C-48, C-29 |
| D4 可靠性与升级运维（核心） | 2.5 / P0 | 7–11 | D2, D6a（Windows CI） | C-20, C-23, C-25, C-26, C-28, C-29, C-04, C-16, C-21, C-22 |
| D4-Windows A 支（可选） | 2.6 / P1 | 2–3 | Q4, D6a | C-16, C-21, C-22, C-04 |
| D5 契约 SDK 与适配器分发 | 2.6 / P1 | 6–10 | D3, D6a, Q2/Q3 | C-03, C-44, C-49, C-52 |
| D6a CI 门禁、构建冒烟与发布供应链 | 2.5 / P0 | 7–11 | Q2, Q5, D7a | C-19, C-31, C-32, C-33, C-34, C-35, C-36, C-37, C-38 |
| D6b 证据传播、文档最小集与仓库瘦身 | 2.6 / P1 | 8–12 | Q6, D6a, D7b | C-53, C-54, C-57, C-58, C-59, C-60 |
| D7a 导入方向与 canonical 字节向量闸门 | 2.5 / P0 | 1–2 | D6a | C-01, C-02, C-71 |
| D7b 产品表面收敛与兼容治理 | 2.6 / P1 | 3–6 | D4, D5, D6a | C-03, C-05, C-08, C-10, C-15, C-55 |
| D8 条件性主线实验轨道 | 2.6 后 timebox / P2 | 预登记约 1–2；运行预算待 Q7c | 2.6 退出, Q1, Q7c | C-61, C-62, C-63, C-64, C-65, C-66 |
| 3.0 条件性合并 | 3.0 / 闸门 | — | Q1, D8 结果, 2.5/2.6 退出 | C-05, C-06, C-07, C-08, C-70, C-71 |

**2.5 合计**：约 30–48 人日、6–9 周（含 D4 核心与 D6a、D7a）。若限 4–6 周，需约 1.5 FTE 或把 D4 Windows A 支/部分 D4 移入 2.6。  
**2.6 合计**：约 17–31 人日、4–6 周（视 Q4）。

---

## 3. 并行波次与文件域

### Wave 1（当前启动）

| 线 | 范围 | 主文件域 | 说明 |
| :--- | :--- | :--- | :--- |
| D1 | 定位与声明对齐 | `README*.md`, `pyproject.toml`（仅 description）, `src/rpe_harness/__init__.py`, `docs/`, `THIRD_PARTY_NOTICES.md`, `src/rpe_harness/operations.py`（仅 59 行文案）, `src/rpe_harness/host_cli.py`（仅 help 文案）, 新增文档一致性测试 | 只改文案/元数据/文档与对应测试，不改执行语义 |
| D2 | 信任边界 fail-closed | `integrations/hermes_session.py`, `inbox.py`, `operations.py`, `proposal.py`, `server.py`, `storage.py`, `runtime.py`, `tests/`（安全回归） | 先红测；与 D1 在 `operations.py` 可能各改不同行，合并时以主线为准 |
| D6a | CI 门禁、构建冒烟与发布供应链 | `.github/workflows/ci.yml`, `release.yml`, `pyproject.toml`（工具配置）, `tests/` 夹具与可移植性, `scripts/`, `data/` | 不改 README（D1/D3 负责）；不接入 D7a 校验（等其落地后再挂） |

### Wave 2（Wave 1 合并后）

| 线 | 范围 | 说明 |
| :--- | :--- | :--- |
| D3 | 首次成功路径 | 依赖 D1（文档）、D2（错误/安全语义）、D6a（CI 冒烟）；主改 `host_api.py`, `mcp_server.py`, `cli.py`, `host_cli.py`, `operations.py`, `inbox.py`, `proposal.py`, `capability_catalog.py`, `skill_inspection.py`, `integrations/dsh/*`, README |
| D4 | 可靠性与升级运维核心 | 依赖 D2；主改 `storage.py`, `proposal.py`, `operations.py`, `runtime.py`, `contracts.py`, `execution.py`, `verification.py`, `review_selection.py`, 只读入口等；严格按 D4-00 → D4-01 → D4-02/03/04 顺序 |
| D7a | 导入方向 + 字节向量闸门 | 依赖 D6a 的 CI 结构；在 D6a 合并后启动，与 D3/D4 文件重叠小（新增脚本/测试 + ci.yml 接线） |

### Wave 3（2.5 收口后 / 2.6）

| 线 | 范围 | 说明 |
| :--- | :--- | :--- |
| D5 | 契约 SDK 与适配器分发 | 依赖 D3、D6a；以新增文档/示例包为主，少量 `contract_sdk.py`/`dev_contracts.py` |
| D6b | 证据传播、文档最小集与仓库瘦身 | 依赖 D6a、D7b；append-only，不改旧证据字节 |
| D7b | 产品表面收敛与兼容治理 | 依赖 D4、D5、D6a |
| D4-Windows A 支 | 可选（Q4），仅选 A 时实施 | 2.6 实施，实机与 Windows CI 为前置 |

### Wave 4

D8 预登记（2.5/2.6 只做预登记，不改产品/MCSI 字段、不跑 LLM 实验）→ 2.6 退出后按 Q7c 决定是否启动 4 周 timebox 研究预览；3.0 取决于 Q1 与实验是否过线。

---

## 4. 任务清单

> 每个工作流先列任务，再列该工作流的退出验收。`文件域` 与设计稿 §4.3.0 文件所有权表一致。

### D1 定位统一与「声明=实现」（P0 · 2.5 · 2–3 人日）

- [x] **D1-01 对外定位口径统一（Q1 默认值）**
  - 内容：README 中英、`pyproject.toml:8` description、`src/rpe_harness/__init__.py:1` docstring、GitHub description/topics（人工项，在报告中列出待办）统一为「本地可验证执行与审批内核」；`docs/capability-addressing.md`、`docs/mcsi-spec.md` 标「研究预览」；补「能力面是确定性数据清洗/变换（CSV/JSON/env/SQLite），不是泛编程文件操作平台」与「不适用场景」；写清目标用户。
  - 覆盖：C-09, C-50, C-56
  - 验收：四处定位元数据一致；非目标/不适用场景段落存在；研究预览标记存在。
- [x] **D1-02 宿主适配器叙述拆分**
  - 内容：README:58 拆行——DSH 保留 `execFile`/`host_id`/handoff 描述；Hermes 改为原生插件（`rpe_task`、hooks、events submit/broker、独立 gate）并链接 `integrations/hermes/README.md`；MCP 客户端列表移除无配置/无测试的 Hermes，或补配置与测试（二选一并在报告说明）；逐类宿主列明 MCP/原生插件支持状态。
  - 覆盖：C-67
  - 验收：README 中英与 `integrations/hermes/README.md` 一致；无把 Hermes 写成薄桥/`host_id` 的表述。
- [x] **D1-03 文档、徽标与元数据校正**
  - 内容：徽标/表头改「6 ready + 1 adapter-gated」；中文 `README.zh-CN.md:227` Honest Limits 补齐 `unshare_pid`/`fallback_no_pid_namespace`、`candidate_execution_available=false`、postflight、Linux/Windows 边界；`THIRD_PARTY_NOTICES.md` 增 openpyxl（MIT）、cloudpickle（BSD-3-Clause）并写明 MIT 仅覆盖自身代码；`docs/architecture.md` 标 1.6 历史或重写；`operations.py:59` 改 seven；`host_cli` help 补 execute/handoff；统一依赖描述（两个运行时依赖 vs dev 可选）；修复 README:236 失效链接。
  - 覆盖：C-10, C-45（文案部分）, C-56, C-68, C-69, C-53（依赖描述部分）
  - 验收：中英 Honest Limits 术语集合一致；许可条目覆盖全部运行时依赖；README 链接无死链；CLI help 列全 7 方法。
- [x] **D1-04 竞品对比表修订**
  - 内容：每个对比对象标版本/日期/链接；按替代品分组补宿主原生权限/沙箱/审批与「直接用脚本」两行；补「不适用场景」；删除或澄清 TrueForge。
  - 覆盖：C-51
  - 验收：表中每条外部事实可追溯；不会把 RPE 与「直接用脚本」差异写成不公平比较。
- [x] **D1-05 文档一致性测试**
  - 内容：新增测试（建议 `tests/test_docs_consistency.py`）：description/徽标/capabilities 一致；中英 Honest Limits 术语集合一致；README 链接锚点检查；非目标段落存在。
  - 覆盖：C-38（文档部分）, C-10
  - 验收：新增测试在本机 `pytest` 通过；无需网络即可运行。
- **D1 退出验收**：上述测试全绿；`git grep` 检查定位/版本/五方法残留为 0；报告列出 GitHub 元数据人工待办项。

### D2 信任边界 fail-closed（P0 · 2.5 · 6–10 人日）

- [x] **D2-01 红测先行**
  - 内容：先写失败测试（可先提交为跳过的红测或已知失败用例）覆盖：Hermes 沙箱进程写 `rpe_confirmations/rpe_proposals/runs` 必须失败；spool 注入/重放/类型混淆被拒；alice 不能批 bob；无配对/无凭据（含 `--allow-headless`）批准被拒；同 UID 仅靠 HTTP/CSRF 无法批准；handoff 后旧 `confirmation_id` 执行失败且无产物；serve 写接口默认禁用；状态目录 0700 / DB 0600。
  - 覆盖：C-11, C-12, C-14, C-15, C-17, C-18
  - 验收：fail-before 命令与输出留存；红测用例名与后续实现提交对应。
- [x] **D2-02 C-11 切断 Hermes 沙箱对主账本的写通路**
  - 内容：`runs.sqlite` 及 `-wal/-shm/-journal`、`.leases` 移出 Hermes 沙箱可写根；子进程只写最小非特权遥测/进度 spool（严格 JSONL、有界、独立目录）；父进程按严格 schema + 事件类型 allowlist（observation/progress 等）接收；confirmation/approval/状态迁移只能父进程构造，子进程不得提交。
  - 覆盖：C-11
  - 验收：沙箱进程写权威表失败；spool 注入/重放/类型混淆被拒；合法事件成功；Hermes 主流程回归通过。
- [x] **D2-03 C-12/C-18 inbox 审批认证升级**
  - 内容：`POST /api/approve`、`/api/cancel` 强制 `server.owner_filter` 与 body owner 比对；一次性配对码 + 会话 cookie（TTY 输出、短 TTL、尝试上限、速率限制；不进入 GET HTML、日志、`/api/pending`；未配对 GET 不返回含 CSRF 页面）；所有模式默认 fail-closed；`--allow-headless` 为无 TTY 显式运维模式但**不跳过认证**（仅独立 OS 用户/服务凭据或用户在场预置的短 TTL 配对凭据，否则拒绝）；0600 token 仅 experimental，不计入 trusted human confirmation 通过标准。
  - 覆盖：C-12, C-18
  - 验收：alice 不能批 bob；无配对/无凭据（含 headless）被拒；同 UID 仅靠 HTTP/CSRF 无法批准；相关现有 inbox 测试按新语义更新。
- [x] **D2-04 C-14 handoff 同事务撤销源确认**
  - 内容：handoff 在同一事务内 tombstone 源 operation/confirmation；execute 检测 lineage 拒绝旧 confirmation，返回 stale/revoked；测试旧 cid 失败且无产物。
  - 覆盖：C-14
  - 验收：新增回归测试；现有 cross-host handoff 测试适配。
- [x] **D2-05 C-15 遗留 serve 写接口默认禁用**
  - 内容：`server.py` 写接口（`/run`、`/events`、`/reload`、`/skills/state`、`/runs/<id>/cancel`）默认禁用；仅显式 `--enable-write`（experimental）开启并需 bearer token（TTY 或 0600 文件，仅防其他 OS 用户）+ `--workspace` 限制；修正 `tests/test_v232_hardening.py:602-606`。
  - 覆盖：C-15
  - 验收：默认拒绝测试；显式开启后带 token 可用；原有硬化测试保持通过。
- [x] **D2-06 C-17 状态目录与账本权限**
  - 内容：状态目录 0700；SQLite 及 `-wal/-shm/-journal` 0600（不依赖 umask）；权限断言测试。
  - 覆盖：C-17
  - 验收：umask 022 下实测权限符合；相关已有测试通过。
- [x] **D2-07 验收与文档收口**
  - 内容：三平台 CI 红测通过（本机至少 macOS 全套相关测试 + 报告列出未跑的 Linux/Windows）；同 UID 攻击者红测覆盖 inbox/spool/serve；未闭合写接口默认禁用并写入 Honest Limits；如实现需要新守护进程/新数据库则移出待办——只允许最小 spool 文件协议。
  - 覆盖：C-18
  - 验收：报告给出测试清单与结果；README Honest Limits 更新（与 D1 协调，D2 只交文案建议）。
- **D2 退出验收**：D2-01 红测全部转绿；Hermes/spool 回归、inbox 10 项原有测试、`test_v232_hardening`、`test_cross_host_handoff` 通过；无新常驻进程/新数据库。

### D3 首次成功路径：安装→可发现→审批→产物（P0 · 2.5 · 7–11 人日）

- [x] **D3-01 安装渠道（Q2）**
  - 内容：按 TestPyPI→PyPI OIDC 准备发布流程与说明（实际发布须用户确认）；README 首选 `pip install rpe-harness==2.5.0`（版本随 2.5 发布时确定），未发布前明写「未上 PyPI，使用 Release wheel」。
  - 覆盖：C-52
  - 验收：README 安装说明与实际分发状态一致；发布流程在 D6a 工作流中可演练（不实际推送 PyPI）。
- [x] **D3-02 capabilities 自描述与平台 readiness**
  - 内容：`HostAPI.capabilities` / `rpe_capabilities` 返回每个合约的 `description/input_formats/required_execution/execution_fields/option_keys/constraints/contract_version` 及平台前提；`capability_catalog.resolve`/HostAPI 按平台与沙箱前置过滤；非 darwin 的 `xlsx.inspect` 必须 unavailable/明确 reason，不得 ready；MCP `draft.execution` 按 capability 给 properties/oneOf；`plugin_load_errors` 进 capabilities/CLI/MCP；`ready` 定义：本平台可执行且可导出 JSON Schema，`schema_pending` 不计 ready。
  - 覆盖：C-04, C-42, C-44, C-56
  - 验收：当前平台 ready 集合 100% 可仅凭 capabilities 构造通过 `_review_rows` 的 draft；非 darwin readiness 单测；plugin load error 可见测试。
- [x] **D3-03 Quickstart、恢复与 inbox 展示**
  - 内容：README MCP 节给完整 draft（requirements/quote/fields）、预期 `awaiting_confirmation`、审批与产物路径；HostAPI 示例内联完整 `request_payload`；新增 `docs/troubleshooting.md` 按 `needs_context/unsupported/stale/forbidden/too_late/rejected/interrupted` 给原因/下一步/是否新提案；inbox CLI 审批后输出 artifact、verdict/verification、error（失败非零退出），与 Web 一致；`render_review` 支持 locale（至少中/英）或结构化英文关键字段，展示层本地化不得改变规范摘要/digest（必要时信封版本化并保留兼容测试）。
  - 覆盖：C-29, C-43, C-48, C-41
  - 验收：README 代码块可运行测试；inbox CLI 输出字段与 Web 对齐；摘要兼容测试通过。
- [x] **D3-04 错误契约与退出码统一**
  - 内容：CLI、MCP 初始化/`handle_message`、inbox 捕获 `sqlite3.Error`/`RuntimeError`，输出结构化 JSON/JSON-RPC error 而非 traceback；host 子命令对 forbidden/stale/needs_context/unsupported/rejected 统一非零；缺 `--trusted-action` 返回可操作错误并非零；help 列全 7 方法；预检返回具体 missing/errors；文档化 MCP `isError` 约定。
  - 覆盖：C-40, C-45, C-46
  - 验收：坏库/锁库/缺参数用例无 traceback、退出码符合矩阵；help 快照测试。
- [x] **D3-05 路径与 Node 桥**
  - 内容：受信任 `--db`/workspace 先 `expanduser().resolve()`，模型 input/output 保持严格无软链；报错含参数名；DSH 外层 timeout 按 `--timeout+15s` 或自动解析；pythonPath 按平台默认（Windows `python`，POSIX `python3`），支持 `RPE_HARNESS_PYTHON`；README 注明 Node >=20/venv 前提；DSH `modelTools` 补 `rpe_reconcile_task` 或明示差异。
  - 覆盖：C-39, C-41, C-47
  - 验收：macOS `/tmp` 软链路径用例通过；DSH `node --test` 通过；README 前提写明。
- [x] **D3-06 CI 冒烟（与 D6a 共用）**
  - 内容：干净 venv 安装 wheel/sdist 后跑 `rpe-harness host capabilities`、MCP initialize/`tools/list`、README 代码块与 quickstart。
  - 覆盖：C-34, C-38
  - 验收：冒烟 job 在 D6a 的 CI 中通过；README 代码块测试全绿。
- [x] **D3-07 验收**
  - 内容：三平台（Windows 按 Q4 支）干净环境按 README 得到通过产物且无 traceback；当前平台 ready 集合 100% 可构造 draft；非 darwin `xlsx.inspect` 不得 ready；错误、退出码、软链、inbox 展示、英文/结构化摘要测试通过。
  - 覆盖：C-04, C-38, C-39…C-48
  - 验收：报告附命令与输出；无法导出 schema 的能力只能标 `schema_pending` 并从 ready 移除。
- **D3 退出验收**：D3-01..D3-07 完成；三平台干净环境脚本成功；`docs/troubleshooting.md` 可检索所有状态码。

### D4 可靠性与升级运维（P0 核心 · 2.5 · 7–11 人日；Windows A 支另计 2–3 人日·2.6）

- [x] **D4-00 迁移/回退设计先行（C-29 + C-05 最小面）**
  - 内容：新增 `doctor --db`（只读 integrity_check、user_version、残留租约/暂存）与 `snapshot --db`（停写/写锁内 integrity_check + Backup API + hash/版本）；`user_version` 规则：新库写当前水位、新版本读水位，`>当前` 返回结构化 `state_schema_too_new` 且不写入；旧版 2.4.1 从未读 `user_version`——设置水位不能追溯阻止旧二进制，保护只靠升级前快照/发布说明/运维约束；`user_version=0` 视为 legacy，doctor 报告；迁移顺序：C-17（D2）→ snapshot/doctor/user_version + 演练 → C-23 列增 → C-21/C-16（A 支）→ C-25；每步先 snapshot 与回退演练；双向验收：2.5 读 2.4.1 库，记录 2.4.1 读写 2.5 库的结果。
  - 覆盖：C-05, C-29
  - 验收：0/当前/未来版本单测；坏库 doctor 非零；升级→snapshot→回退演练通过并入库。
- [x] **D4-01 C-23 execution claim 生命周期**
  - 内容：`rpe_proposal_executions` 增 `claimant`/`lease`/`admitted_at`（按 D4-00 迁移/回填）；合成 running 前核对 runs/events 与 lease；reconcile 对 abandoned NULL claim 收敛为 `interrupted/abandoned`（不重放），cancel 同路径；崩溃注入测试。
  - 覆盖：C-23
  - 验收：崩溃注入测试证明不再永久 running/too_late；现有恢复测试通过。
- [x] **D4-02 C-20 + C-28 统一 WAL 与只读连接**
  - 内容：`_enable_wal` 提升共享 helper（保留 busy_timeout、仅重试 `SQLITE_BUSY` 及扩展码）；新增 `storage.connect_read_only(path)`（先 `_read_only_database_path`，再 `mode=ro` + `query_only=ON`，`try/finally` 显式 close）；替换 `skill_gate`/`hermes_address`/`hermes_gate`/`integrations/hermes`/`capability_catalog` 等裸连接；隔离副本用同组负例测试锁定；补 DELETE 模式并发写锁双进程回归、符号链接/非常规文件一致性、连接关闭断言。
  - 覆盖：C-20, C-28
  - 验收：并发首切 WAL 不再 0.00s 失败；所有只读入口走统一 helper；回归通过。
- [x] **D4-03 C-26 错误分类**
  - 内容：仅结构/摘要/状态不匹配转 `SelectionChanged`；`SQLITE_BUSY/LOCKED/SNAPSHOT` 与 I/O 错误保留可重试（不写 rejected、不消耗事件）；测试覆盖。
  - 覆盖：C-26
  - 验收：暂时性错误后任务可重试成功；永久性错误仍正确拒绝。
- [x] **D4-04 C-25 CSV/XLSX 字节预算与重复读取**
  - 内容：内置 CSV/XLSX 默认预算（可配置）：输入 ≤16 MiB、输出 ≤16 MiB、解压后总量 ≤64 MiB、压缩比 ≤100:1、成员数 ≤2048；XLSX 解压按实际读取字节计数，不能只信 `ZipInfo`，超限在 openpyxl 前拒绝；去重路径单次读取/解析或显式缓存；publish/verify 流式哈希；补读取次数与内存峰值断言；CSV 默认同样受输入上限，仅用户显式配置可放开并提示风险；超大文件流式解析器不做。
  - 覆盖：C-25
  - 验收：超限/解压炸弹用例在解析前被拒；读取次数与内存峰值断言通过。
- [x] **D4-05 Windows B 支（2.5 默认）**
  - 内容：README/capabilities fail-closed 声明：evolution/assets 在 Windows 返回 unsupported，不运行、不承诺；删除无条件「Windows 子集全绿」表述；`sandbox_capabilities` 诚实输出保持。
  - 覆盖：C-16, C-21, C-22（作为 B 支背景）, C-13（已披露边界，不扩展）
  - 验收：Windows 上相关入口返回 `unsupported` 并有单测（在可运行环境或模拟分支）。
- [x] **D4-06 Windows A 支（Q4=A，2026-12-16 实施）**
  - 内容：实机矩阵 macOS/Linux/Windows；把 evolution/assets/host_facade/proposal/review_execution_selection/recovery 测试纳入 Windows CI 并全绿；C-21 用 Windows 句柄级校验（如 `CreateFileW` + `FILE_FLAG_OPEN_REPARSE_POINT`、`GetFinalPathNameByHandle`），逐组件 `lstat` 仅辅助；C-22 `LK_NBLCK` 有界轮询 + 抖动 backoff（建议 50ms 指数至 2s、±20% 抖动）、默认 300s 可配、超时抛结构化 `lock_timeout`（可重试）、>10s 双进程长持有锁回归；C-16 拦 junction/reparse（`os.lstat`+`ctypes` 兼容 3.11；`Path.is_junction()` 仅 3.12+）；C-04 真实 Linux/Windows readiness 复验，非 darwin 不得 ready。
  - 覆盖：C-04, C-16, C-21, C-22
  - 验收：A 支实机全绿或维持 B 支声明；未完成不得宣称支持。
  - 实施记录：新增跨平台无跟随目录权威 `safe_fs.py`（POSIX `dir_fd`/`O_NOFOLLOW`；Windows `CreateFileW` reparse-point 句柄 + `GetFinalPathNameByHandleW` 绑定 + `FileAttributeTagInfo`）；assets/evolution/路径绑定/只读存储/路径事实/技能目录/运行时/恢复入口改用句柄级或 reparse 校验；`file_lock.py` 改为 `LK_NBLCK` 有界轮询 + 50ms→2s ±20% 抖动、默认 300s（`RPE_LOCK_TIMEOUT` 可配）、结构化可重试 `lock_timeout` 与 >10s 双进程回归；`platform_support` 声明 evolution/assets 支持（Windows 仍 `host_acl_only` 且不对同 UID 提供隔离）；`tests/test_d4_windows_a.py`（NTFS junction）、`tests/test_d4_locks.py` 与 Windows 测试适配新增；`.github/workflows/ci.yml` Windows job 纳入 evolution/assets/host_facade/proposal/review_execution_selection/recovery/maintenance/D3/D4 测试。
- [x] **D4-07 验收**
  - 内容：逐项 fail-before/pass-after；doctor 坏库非零；升级→snapshot→回退演练；未来 `user_version` 拒绝；C-28 全入口一致；C-25 超限/解压炸弹/读取次数/内存峰值；任何迁移不通过演练不得发布。
  - 验收：报告附测试清单与结果。
- **D4 退出验收**：D4-00..D4-07 完成（A 支 D4-06 于 2026-12-16 随 Q4=A 推进完成）；释放到共享库的写事务不再长时间持锁；所有只读入口统一。

### D5 契约 SDK 与适配器分发（P1 · 2.6 · 6–10 人日）

- [x] **D5-01 插件作者指南**
  - 内容：新增 `docs/contract-plugin-sdk.md`：五字段与 requirements/quote/fields 覆盖规则、`validate_options` 错误约定、`execute`/`verify` 返回约定（`passed is True`）、entry point 组名、假宿主测试、`rpe.contract/v1` 兼容与 `contract_version` 升级规则。
  - 覆盖：C-49
  - 验收：文档包含可复制示例；与 `contract_sdk.py` 实际行为一致。
- [x] **D5-02 可安装示例包**
  - 内容：新增 `examples/contract-plugin-package/`：entry point、通过用例与被独立 Oracle 拒绝用例；CI 干净 venv 安装后断言 capabilities 可见、导入失败可见 `plugin_load_errors`。
  - 覆盖：C-49, C-44
  - 验收：CI 安装与发现测试通过。
- [x] **D5-03 公开假宿主 fixture 与能力元数据**
  - 内容：公开假宿主 fixture；ContractPlugin 元数据进 capabilities/MCP（与 D3 共享）。
  - 覆盖：C-49, C-42（元数据部分）
  - 验收：fixture 可被外部插件测试复用；元数据测试通过。
- [x] **D5-04 适配器分发**
  - 内容：DSH 发 npm 或明标 reference implementation/需 clone + vendoring；Hermes `plugin.yaml` 纳入版本守卫或说明独立版本轨道/兼容范围（注意 `hermes_session.py:459` 会按 `__version__` 重生成，漂移只影响手工复制者）。
  - 覆盖：C-52
  - 验收：README/集成文档描述与分发物一致；版本守卫测试或明确说明。
- [x] **D5-05 C-03 发行边界时间表**
  - 内容：2.6 wheel 保留 `experiments` 为私有子包，加弃用说明与「禁止新增外部引用」断言（零引用 `cold_skill_test`/`stress_test` 可删）；正式移除放 2.7/3.0（Q3 明确导入破坏）；适配器优先 package data + `importlib.resources` 留单一发行物；若独立包须写版本来源、发布流程、与单一版本源的张力及额外成本；CI 断言 wheel 清单（无公开 experiments API/无新增外部引用）。
  - 覆盖：C-03
  - 验收：wheel 清单断言测试通过；弃用说明存在；相关导入测试通过。
- [x] **D5-06 验收**
  - 内容：外部开发者按指南完成首插件并跑通（小样本，记录来源与步骤）；示例可安装可发现；schema 不能导出则同 D3 标 `schema_pending`。
  - 验收：报告附小样本结果或标注未验证。
- **D5 退出验收**：指南、示例包、测试、分发与 wheel 边界断言全部就位。

### D6a CI 门禁、构建冒烟与发布供应链（P0 · 2.5 · 7–11 人日）

- [x] **D6a-01 CI 全量测试与收集项覆盖**
  - 内容：Linux job 跑全量 pytest（或由单一 manifest 生成列表）；元测试断言 `tests/test_*.py` 对应 collected items 全覆盖（exclusion 带 reason + 到期日，优先零排除）；纳入硬化测试、版本守卫、inventory 测试。
  - 覆盖：C-31
  - 验收：本地可复现的 manifest/元测试；收集项覆盖率 100%（基线 3,486 项口径，新增测试后同步增长）。
- [x] **D6a-02 构建冒烟（与 D3 共用）**
  - 内容：构建 sdist+wheel，干净 venv 安装并跑 `host capabilities`、MCP 初始化、最小 HostAPI、版本校验。
  - 覆盖：C-34
  - 验收：CI job 通过；可本地用 `python -m build` 复现。
- [x] **D6a-03 发布依赖 CI 的可执行设计**
  - 内容：`ci.yml` 提供可复用 `workflow_call` 测试/lint 入口；`release.yml` 由 `v*` tag 触发，调用同一 reusable workflow 或同工作流 `needs` 测试 job；tag commit 与测试 commit 绑定（job 内断言 HEAD==tag 目标）；artifact 名带 commit SHA 防旧提交/旧 artifact 覆盖（若用 `workflow_run` 必须校验 `head_sha`==tag 目标并绑定同 run artifact，否则不得发布）；顶层 `permissions: contents: read`，release job 单独 `contents: write` + `id-token: write`；checkout `persist-credentials: false`。
  - 覆盖：C-19, C-31
  - 验收：workflow 语法检查（actionlint/静态解析）、dry-run 设计评审；release 依赖同提交 CI 成功。
- [x] **D6a-04 供应链加固**
  - 内容：锁定构建/测试工具版本；PyPI OIDC Trusted Publishing + attestations（替换长期令牌路径，按 Q2）；release 构建后生成并上传 `SHA256SUMS`；inventory_check 等自托管检查与公开发布 job 的权限/条件审阅。
  - 覆盖：C-19
  - 验收：release.yml 权限最小且显式；token 清理路径完成或标注需用户配置 OIDC。
- [x] **D6a-05 可移植性、Python 版本与静态门禁**
  - 内容：移除无理由 `-k`；registry 6 包与 receipt 夹具迁 `tests/fixtures`；清 `/Users/audrey` 本机路径（含 79 处 data 本机路径、`scripts/rpe` 解释器候选）；对齐 Python（Q5：`>=3.11`，矩阵 3.11–3.14，C-16 兼容实现；或 `>=3.12`）并同步 pyproject/README/docs/ruff；Windows timeout 15–20 分钟、Linux/macOS 20–30 分钟；`pytest-timeout` + `filterwarnings`（逐条 ignore 注原因）；ruff 启 E/W/I/F 并覆盖 scripts/integrations/examples。
  - 覆盖：C-32, C-33, C-35, C-36, C-37
  - 验收：`git grep '/Users/audrey'` 为 0；新增静态检查在现有代码上通过或列出基线；CI 配置显式超时。
- [x] **D6a-06 验收**
  - 内容：新机器 clone + install + pytest 全绿（仅带原因 skip）；收集项覆盖 = 100%；release 依赖同提交测试且权限最小、含 SHA256SUMS；build smoke 通过；不稳定测试修复或带原因降级，禁止无说明 `-k`。
  - 验收：报告附命令与输出；CI 配置 diff 可审阅。
- **D6a 退出验收**：D6a-01..D6a-06 完成；发布流程依赖同提交 CI 成功且权限最小。

### D6b 证据传播、文档最小集与仓库瘦身（P1 · 2.6 · 8–12 人日）

- [x] **D6b-01 Append-only 证据策略（C-58/C-59/C-60）**
  - 内容：历史 JSON/旧 manifest/旧哈希字节不变；README 标 v2.3.2 为 **historical scoring** 并引用评分器差异；需更正 `wall_time_speedup_x`/口径字段时，新增带 `correction` 说明的新版本 JSON/新 manifest（不改旧文件）；`evidence.sha256` 只列受控文件；被忽略本地日志以「大小 + 预期 hash + 本地保留说明」单列，不进 clean-checkout 必过校验；`replay.py` 最小输入纳入版本控制或从 Git 对象重建；修复 dangling prospective 链接并落盘 0/20；明确重建责任（release owner 用 `verify_public.py`）与证明方式（旧文件 git blob hash 与 `a468b7c49` 一致，新文件纯新增 + correction）；说明 `verify_public/replay` 对受控必过、本地日志可选报告缺失的兼容。
  - 覆盖：C-58, C-59, C-60
  - 验收：`git archive HEAD reports/release-2.4.1` 后受控 manifest 通过且 `replay.py --help` 可运行；旧历史文件 hash 与基线一致；新 correction 文件与说明存在；0/20 可追踪。
- [x] **D6b-02 README 基准校正**
  - 内容：C3 表分列正向任务/负例探针，默认降幅只报正向；说明 2 正例 + 2 负例、探针 RPE 0 模型调用、Codex CLI/Gemini 口径与不可外推、v1.18.0 历史数据；「five runs」改「five model runs」。
  - 覆盖：C-58, C-59
  - 验收：README 中英一致；数字可追溯到记录。
- [x] **D6b-03 开源最小集**
  - 内容：CONTRIBUTING、SECURITY、Issue/PR 模板、CHANGELOG 索引；`docs/superpowers` 标「历史计划」并修失效引用；统一依赖描述。
  - 覆盖：C-53
  - 验收：新机器按 CONTRIBUTING 可跑通测试；模板存在。
- [x] **D6b-04 英文文档最小集**
  - 内容：译 release 2.4.1、host-selected-delivery、capability-addressing、两份 integrations README；其余标 `[ZH]`；中文锚点换英文 ID。
  - 覆盖：C-54
  - 验收：README 英文链接指向英文锚点；翻译覆盖最小集。
- [x] **D6b-05 仓库瘦身（Q6，执行前再次确认）**
  - 内容：reports 只留索引与 README 引用报告（目标 <200 受控文件），其余迁 archive/orphan 分支或 Release 资产；停止跟踪 wheel/pytest 日志/>500KB JSON 并加 ignore；保留 sdist exclude `/reports`。
  - 覆盖：C-57
  - 验收：受控 reports <200；被引用报告可访问；`git archive` 后受控证据仍可复验。
- [x] **D6b-06 验收**
  - 内容：见 D6b-01 验收 + CONTRIBUTING 新机器全绿、README 零死链、受控 reports <200。
  - 验收：报告附清单与命令。
- **D6b 退出验收**：任何改写旧证据哈希或历史结论的方案不得实施；上述验收全绿。

### D7a 导入方向与 canonical 字节向量闸门（P0 · 2.5 · 1–2 人日）

- [x] **D7a-01 导入方向门禁**
  - 内容：CI AST 导入方向检查，禁止核心新增导入 `integrations.*`/`evolution.*` 私有符号（allowlist 只减不增）。
  - 覆盖：C-01, C-02
  - 验收：新增违规测试变红；现有基线快照可解释。
- [x] **D7a-02 canonical 字节向量**
  - 内容：canonical JSON/SHA 跨模块固定字节向量测试（含沙箱隔离副本）。
  - 覆盖：C-71
  - 验收：向量测试覆盖已识别实现；不改变现有规范化输出。
- [x] **D7a-03 验收**
  - 内容：gate 与向量测试进 CI；无法清零时允许基线快照但禁止新增，3.0 前清零。
  - 验收：CI 通过且测试可本地运行。
- **D7a 退出验收**：gate 生效，新增违规必红。

### D7b 产品表面收敛与兼容治理（P1 · 2.6 · 3–6 人日）

- [x] **D7b-01 产品表面与命令分组**
  - 内容：冻结声明（evolution/assets 维护模式，技能只走 adapter 边界）；serve 写接口默认禁用（D2 已做，这里核对）；旧 JSON route 标 legacy 并移出一级导航；20 子命令分稳定/实验（不删命令）+ help 快照。
  - 覆盖：C-08, C-15
  - 验收：help 分组快照测试通过。
- [x] **D7b-02 兼容政策与版本/发行追溯**
  - 内容：兼容政策（`rpe.host/v1`、MCP 工具集合、数据库/审批摘要、契约版本）；2.4.0 类旧版不可读变更按 major 或标兼容等级；单一版本源，一致性检查扩到 README 字面量与 Hermes 模板；发行追溯策略（tag Actions + SHA256SUMS 为正式资产、`dist/` 不追踪、历史 wheel 带 commit/校验和）并清陈旧 `dist/`。
  - 覆盖：C-03, C-05（兼容部分）, C-10, C-55
  - 验收：版本一致性覆盖 README/plugin 模板；升级/回退演练；发行追溯说明与 SHA256SUMS 一致。
- [x] **D7b-03 验收**
  - 内容：help 分组快照、版本一致性、升级/回退演练、发行追溯说明、D7a gate 无新增违规。
  - 验收：上述测试全绿。
- **D7b 退出验收**：产品表面稳定/实验分组明确，兼容政策与版本单一源落地。

### D8 条件性主线实验轨道（P2 · 2.6 后 timebox · 预登记先做）

> 2.5/2.6 只准备预登记，不改产品/MCSI 字段、不跑 LLM 实验；实际运行在 2.6 退出后的独立 timebox（建议 4 周），预算/最大会话数由 Q7c 批准，未批不启动。MCSI 字段按研究预览弃用流程：保留读取兼容、标 deprecated，至少一个 minor 后移除。

- [x] **D8-01 MCSI 纪律（2026-12-16 按用户「待决策项推进」提前实施；未运行 LLM 实验）**
  - 内容：移除/重命名自报 `context_tokens_saved` 与 500 字节 `is_minimal`（或改宿主观测字节）；统一 spec 与代码 16 KiB；`ContextStore.recover` 约束保留属性测试（按弃用流程）。
  - 覆盖：C-61
  - 验收：字段/上限一致；属性测试通过。
  - 实施记录：`context_tokens_saved` 保留读取兼容并触发 `DeprecationWarning`、新状态不序列化该字段；`is_minimal()` 弃用并委托 `within_protocol_limit()`；新增宿主观测 `serialized_bytes()` 与 `MAX_SERIALIZED_BYTES = 16384`；`docs/mcsi-spec.md` 统一 ≤16 KiB；`tests/test_d8_mcsi.py` 增加弃用兼容与多随机种子约束保留属性测试；`reports/preregistration-2026-12-16/PREREGISTRATION.md` §6 追加提前实施记录。
- [x] **D8-02 实验 A 预登记（C-65 修正，仅文档）**
  - 内容：4 能力（`tabular.deduplicate`、`tabular.filter`、`json.patch`、`json.normalize`；注明后两者为 contract_sdk 插件契约），每能力 6 个合法且有独立 oracle 的未见变体（不做固定叉乘；严格 JSON 下「内联注释」非法）；24 输入，配对双臂，每输入每臂 2 次重复 = 96 会话；分析单元 24 输入（重复为嵌套测量，预登记聚合/模型）；固定单一模型/Provider/版本/温度；主终点独立 oracle 产物 + 约束保留正确率，次终点模型可见输入 token、延迟、补取；预登记配对精确 CI 与 MDE（1 输入差异≈4.17pp，5pp 非劣界功效有限）；H1：正确率损失 ≤5pp 且 token 降幅 ≥30%，否则不成立并保留阴性。
  - 覆盖：C-65
  - 验收：预登记文档可在运行前提交并带版本/日期；样本量与停止条件明确。
- [x] **D8-03 实验 B1/B2 预登记（C-66，仅文档）**
  - 内容：B1：16 未见输入 × 2 重复 × 2 臂 = 64 会话；固定内置工具 vs 学习冻结候选；分析单元 16；固定模型/Provider/版本/温度；学习臂全部生成/探测/验收/维护成本计入；主终点独立 oracle 正确率，共同主终点累计总 token；预登记精确 CI/MDE（16 对 1 输入≈6.25pp）；阈值：正确率提升 ≥10pp 且全成本总 token 不升反降则否证。B2：30 人工标注 query（含归档/冷技能与近义）× 规模 50/500/2000/20000；真实条目来源（公开外部能力目录/技能库，记录来源、许可、日期、去重、标注、抽检；禁止复制条目/合成样例凑 20,000；拿不到真实 20k 条则降低最大规模到真实资产支撑范围；独立研究语料须声明不进入产品目录、单独版本、预登记构建/冷热/归档划分/防泄漏）；同模型/工具预算，每格 1 次（必要时预登记 2 次），盲评 top-1/top-5 召回、误召回、冷技能唤回、token/延迟；预登记精确 CI 与跨规模多重比较；阈值：≥2000 时 top-5 召回降 >10pp 或单次 token 增 >2× 即否证；无真实语料则停止或缩小结论。
  - 覆盖：C-62, C-63, C-66
  - 验收：预登记文档完整；语料来源/许可/构建流程已写清或明确「不可得则降规模/停止」。
- [x] **D8-04 实验 C 预登记（C-64，仅文档）**
  - 内容：A 基线 + 正确草案 / B 候选 + 相同草案 / C 候选 + 原文与选件；记录各阶段 token/时间；自然工单先 20 项，写明来源、匿名化/同意、收集失败停止规则；精确检验/CI；不把重复压测折算自然样本。
  - 覆盖：C-64
  - 验收：预登记文档完整。
- [ ] **D8-05 启动门（Q7c）**
  - 内容：2.6 退出后由用户批准预算/最大会话数/时间盒（建议 4 周）；未批不启动；预登记先于运行；固定样本不补样；usage 不归零；阴性保留并冻结对应组件（semantic_skills/xlsx 正则/evolution 扩展）；未过线不更新 README；timebox 到期停止并保留结果。
  - 覆盖：C-62, C-65, C-66
  - 验收：决策记录与结果文件落盘。
- **D8 退出验收**：预登记文档完成（2.5/2.6 范围）；是否运行由 Q7c 决定。

### 3.0 条件性合并（闸门，不在 2.5/2.6 实施）

- [ ] **G3-01 3.0 范围决策（Q1 + D8 结果）**
  - 若 Q1 保留寻址且 C-65/C-66 过线 → 执行以下合并；否则 3.0 = 执行内核 + SDK 稳定版：
- [ ] **G3-02 统一目录/冷技能链路**：C-08 两套寻址栈合流、统一能力目录（C-04/C-42 单一源）。
- [ ] **G3-03 统一 Plan 协议与状态机**：C-06/C-07 集中转换表/状态枚举、四套 Plan DTO 收敛。
- [ ] **G3-04 schema 与 canonical 合并**：C-05 集中 schema 权威/有序迁移；C-71 单一 canonical 实现（向量锁定）。
- [ ] **G3-05 导入方向清零与模块拆分**：C-01/C-02 SCC 拆分、process_tree/sandbox 提升核心；D7a gate allowlist 清零。
- [ ] **G3-06 3.0 退出验收**：破坏性变更附快照迁移/回退演练；`user_version`/`min_reader_version` 对未来版本拒绝（不宣称追溯旧版）；至少一项中心主张正向证据，否则冻结组件；semver/兼容政策生效。

---

## 5. 非目标 / 冻结 / 推迟清单

| 事项 | 处理 | 理由 / 再评估 |
| :--- | :--- | :--- |
| C-01/C-02 SCC 拆分、process_tree/sandbox 提升 | 推迟 3.0；2.5 加 D7a gate | 不阻塞采用；避免为分层停摆 |
| C-05 完整 schema 集中化/迁移框架、C-06、C-07、C-08 合流 | 推迟 3.0；2.5 只做 `user_version` 最小水位、snapshot/doctor、C-23 | 避免一版吞大重构 |
| C-70 拆分、C-71 合并 | 触碰时顺带；2.6 加字节向量 | 风险是漂移非现存缺陷 |
| C-24 锁内重验外移、C-27 暂存回收 sweep、C-30 LIKE/N+1 | 2.6 有余量优先（C-27/C-30 成本低）；C-24 保留 CAS 说明与竞态测试 | P95 是任务总时长非持锁时长 |
| 超大文件流式解析 / 流式 XLSX | 推迟；默认 CSV/XLSX 受 D4 预算，仅显式配置放开并提示 | 先保证内存/稳定性 |
| Windows AppContainer（C-13） | 不做；保持已披露 `host_acl_only`，候选 fail-closed | 已披露取舍，非缺陷 |
| 新宿主、新 MCP 工具、新签名/发行机制、新红队、新 UI | 冻结，仅缺陷修复（Q8） | C-09 投入偏离 |
| xlsx 意图正则 / evolution/assets 主动扩张 | 冻结；新能力走 adapter 边界 | 单域逻辑占目录/维护面 |
| 多步因果图执行器、LLM-as-judge、通用聊天记忆、云编排对比 | 放弃 | 仅 suggestion_only 或非替代品 |
| 复制条目/合成样例扩大产品目录、无 oracle 自动生成能力 | 放弃 | 违背真实技能与实验有效性；D8 B2 独立研究语料除外（不入产品目录） |
| 全仓 alembic、严格类型化/覆盖率百分比目标、全量翻译历史 | 放弃 | 过度工程 |

---

## 6. 阶段退出条件（可核查）

### 2.5 退出（约 6–9 周，30–48 人日）
- 干净机器按 README 得到通过产物且 CI 可复跑（外部小样本另测）；中英 Honest Limits/链接/README 代码块全绿。
- C-11/12/14/15 红测通过且 fail-closed（无配对/无凭据拒绝、同 UID 红测、spool allowlist）。
- capabilities 返回可构造字段与平台前提，当前平台 ready 100% 可构 draft，`schema_pending` 不计 ready；非 darwin `xlsx.inspect` 不得 ready。
- inbox 展示与摘要本地化测试通过；错误/退出码矩阵通过；Linux 全量 pytest、wheel/sdist 冒烟、发布依赖同提交 CI 与权限最小化进入 CI。
- doctor/snapshot 可用且升级→回退演练通过；`user_version` 未来版本拒绝测试通过；Windows B 支声明（或 A 支排入 2.6）；导入 gate 生效。

### 2.6 退出（约 4–6 周，17–31 人日，视 Q4）
- 外部作者按指南完成首插件（小样本验证）；CONTRIBUTING 新机器全绿、CI 收集项覆盖 100%；release 依赖 CI 且生成 SHA256SUMS。
- 受控 `evidence.sha256` 干净检出通过、`replay --help` 可运行、旧历史 hash 未变且有新 correction；wheel 清单断言通过（2.6 保留私有子包/禁止新增外部引用）。
- help 稳定面收敛；D7a gate 无新增违规；A 支实机矩阵全绿（若 Q4 A）。

### 3.0 闸门
- 若 Q1 保留寻址且 C-65/C-66 过线 → 统一目录、冷技能链路、统一 Plan、完整 schema/状态机、旧 route 停用；否则执行内核 + SDK 稳定版。
- 破坏性变更附快照迁移/回退演练；`user_version`/`min_reader_version` 对未来版本拒绝（不宣称追溯旧版）；至少一项中心主张正向证据，否则冻结组件；semver/兼容政策生效。

---

## 7. 进度台账（主线统一回写）

| 任务 ID | 状态 | 分支 / 会话 | 提交 / 验证证据 | 备注 |
| :--- | :--- | :--- | :--- | :--- |
| D1-01..05 | [x] | `claude/rpe-2-5-d1-positioning-46154b` → `rpe-2.5-integration`（合并 `c2131b5fb`） | `8ee00380a`；`tests/test_docs_consistency.py` 9 passed；合并后 578 项回归通过 | 会话 d1-positioning；GitHub description/topics 需人工更新；Linux/Windows 未实机 |
| D2-01..07 | [x] | `claude/rpe-2-5-d2-trust-boundary-416add` → `rpe-2.5-integration`（合并 `3f5ee6022`；回归修复合并 `10d6f7fd2`） | `12d46ec97`（红测 `1f508c94d`→修复 `c062d9ada`→测试适配 `ebfc5267c`→文档）；D2 新测试 39 passed；合并后回归 578 passed；回归修复 `8372ad7ac` | 会话 d2-trust-boundary；Linux/Windows 与真实浏览器未实机 |
| D6a-01..06 | [x] | `claude/rpe-2-5-d6a-ci-gates-582c2c` → `rpe-2.5-integration`（合并 `30dbf6607`） | `7325b2d5c`；收集 3,516 项覆盖 100%；全量 3465 passed / 51 skipped（会话报告）；合并后回归 578 passed | 会话 d6a-ci-gates；GitHub Actions 实跑与 PyPI/TestPyPI OIDC 配置未验证 |
| D3-01..07 | [x] | `claude/rpe-2-5-d3-first-success-ea2e4b` → `rpe-2.5-integration`（合并 `3716359f9`） | `b16e65d33`（8 个主题提交）；D3 新测试+README 契约 47 passed；合并后回归 959 passed | 会话 d3-first-success；Linux/Windows 实机、完整 build-smoke venv 与 PyPI 发布未验证；4 个 native/sandbox 失败为真实 HOME 环境既有问题（干净 HOME 下 skip） |
| D4-00..05,07 | [x] | `claude/rpe-2-5-d4-reliability-762bd1` → `rpe-2.5-integration`（合并 `009ccf08a`） | `18ebec5b6`（5 个提交）；迁移/回退演练记录；D4 新测试 24+ passed；合并后修复 `3b7a783c6`（test_json_runtime 适配 OSError 可重试语义）；合并后回归 959 passed | 会话 d4-reliability；D4-06 原按 Q4 默认推迟，2026-12-16 已另按 Q4=A 实施（见下行） |
| D4-06 | [x] | `main`（feature `ac46fd7bb`，merge `dee86bd00`；作者/提交者 `audrey <auderoy1993@gmail.com>`；已推送 `origin/main`） | 真实 Windows 11 `sv1-win`（Python 3.12.10）CI 同口径集合 911 passed / 23 skipped / 3 subtests（首轮发现并在后续轮次修复 `sandbox-exec` 路径模拟问题）；WSL Ubuntu 24.04 全量结果见跟进报告；本地定向 575 passed / 1 skipped（含新边界用例）；`ruff` 全通过 | 会话主线；验收跟进报告 `reports/acceptance-2026-12-16/FOLLOWUP-2026-12-16.md`；含 C-16/C-21/C-22/C-04、Linux bwrap 读写/遮蔽对等加固、Windows 超时清理重试 |
| D7a-01..03 | [x] | `claude/rpe-2-5-d7a-import-gate-f279b4` → `rpe-2.5-integration`（合并 `98dc7753d`） | `64f3efe94`；55 项新测试；导入方向基线 53 条 / 0 新增 / 0 过期 | 会话 d7a-import-gate |
| D5-01..06 | [x] | `claude/rpe-2-6-d5-contract-sdk-7861a9` → `rpe-2.5-integration`（合并 `aac28c8c1`） | `b14d4f6b6`（4 个提交）；新测试 53 passed；跨分支测试适配 `3333defce` | 会话 d5-contract-sdk；npm/PyPI 发布、外部作者小样本未验证 |
| D7b-01..03 | [x] | `claude/rpe-2-6-d7b-surface-compat-2cbddc` → `rpe-2.5-integration`（合并 `d21c1d25b`） | `5f650d714`；surface/CLI/docs 子集 52 passed；跨分支测试适配 `3333defce` | 会话 d7b-surface-compat；22 个子命令分组（6 稳定 / 16 实验）；历史被跟踪 wheel 15 个待 Q6 |
| D6b-01..04 | [x] | `claude/rpe-2-6-d6b-evidence-docs-04f668` → `rpe-2.5-integration`（合并 `fbc874272`） | `6114e8de7`；证据/文档测试 46 passed；`shasum -c` 55 项 OK；`git archive` 受控 manifest 通过；全量由主线补跑（Wave 3 3709 passed） | 会话 d6b-evidence-docs；D6b-06 见下一行 |
| D6b-05, D6b-06 | [x] | `claude/rpe-2-6-d6b-05-reports-slim` → `rpe-2.5-integration` → `main`（合并 `46adac5bb`；`main` ff 自 `08f3dce19`） | `27bbc0f94`（迁移）/`1552e8dba`（执行记录）；归档分支 `archive/reports-2026-12` @ `60874bee91dcd785b48349659c34080bd41dde0f`；受控 reports 2070→122；索引映射 1951 条逐字节/哈希校验通过；定向 54 passed；最终全量 **3715 passed, 51 skipped, 3 subtests**（557.55s，干净 HOME，`46adac5bb`）；`verify_controlled` 55 OK（工作区与干净 `git archive`）；ruff 全通过 | 报告 `reports/acceptance-2026-12-16/REPORT.md`；`reports/repo-slimming-2026-12-16/MIGRATION.md`；`reports/ARCHIVE_INDEX.md`；归档含历史本机路径仅本机保存；2026-12-16 后续分支清理后归档提交由本地 tag `archive/reports-2026-12` 保留；未发布；Linux/Windows/CI 实机、新机器 CONTRIBUTING 实跑未验证 |
| D8-02..04 | [x] | 主线（未开独立会话） | `reports/preregistration-2026-12-16/PREREGISTRATION.md`；A/B1/B2/C 预登记草案（未运行任何实验） | 运行待 Q7c 批准预算/timebox；阈值与样本量沿用设计稿与 TODO |
| D8-01 | [x] | `main`（feature `ac46fd7bb`，merge `dee86bd00`；作者/提交者 `audrey <auderoy1993@gmail.com>`；已推送 `origin/main`） | `tests/test_d8_mcsi.py` 等 MCSI/D8 定向 77 passed / 3 subtests；本地全量与 WSL 全量结果见跟进报告；`PREREGISTRATION.md` §6 追加实施记录 | 2026-12-16 按用户「待决策项推进」提前实施；未运行任何 LLM 实验 |
| D8-05 | [ ] | 待 Q7c | `reports/preregistration-2026-12-16/Q7C-DECISION.md` | 未批准启动 LLM 实验；待用户提供模型/Provider、货币预算、timebox 起止日期、B2 真实语料/许可与预登记冻结确认 |
| G3-01..06 | [ ] | | | 3.0 条件性 |

**2026-12-16 残留风险处置验证回填（详见 [FOLLOWUP-2026-12-16.md](../acceptance-2026-12-16/FOLLOWUP-2026-12-16.md)）**：
- 本机 macOS（干净 HOME）最终全量：`3762 passed, 58 skipped, 3 subtests passed`（560.29s，退出码 0）；构建冒烟（wheel+sdist 干净 venv）退出码 0，DSH Node E2E（使用项目 Python 3.12）`2 passed`。
- 真实 Windows 11 `sv1-win`（CI 同口径 31 文件）：`911 passed, 23 skipped, 3 subtests passed`（718.70s，退出码 0）；复验中发现并修复超时后临时目录清理被 Windows 瞬时文件占用掩盖原始异常的问题（15 次连续定向回归 0 失败），并清理副设备复制残留的 AppleDouble `._*` 元数据文件。
- WSL Ubuntu 24.04（真实 Linux 内核，bubblewrap 0.9.0）：`3631 passed, 189 skipped, 3 subtests passed`（1285.00s，退出码 0，0 failed）；复验中首轮 37 个平台相关失败已修复：Linux `bwrap` 写入范围与 Harness 包遮蔽对等加固、CLI help 宽度在旧 Python `argparse` 的差异，以及跨平台测试依赖 macOS 专属能力时缺少平台标记/平台就绪模拟的问题。

合并后集成验证（Wave 2，2026-12-16，干净 HOME，Python 3.14.7）：`pytest -q tests` → **3652 passed, 51 skipped, 3 subtests passed**（597.37s）。

合并后集成验证（Wave 3 / 2.6 合并完成，2026-12-16，干净 HOME `/private/tmp/rpe-clean-home-int26`，Python 3.14.7，HEAD `3333defce`）：`pytest -q tests` → **3709 passed, 51 skipped, 3 subtests passed**（552.95s，exit 0）。覆盖 D5/D7b/D6b 合入后的全量测试（含 D6b 会话未跑完的部分）。

最终验收全量测试（2026-12-16，干净 HOME `/private/tmp/rpe-clean-home-final-20261216`，Python 3.14.7，本地 `main` @ `46adac5bb`，D6b-05 合并后）：`pytest -p no:cacheprovider -q tests` → **3715 passed, 51 skipped, 3 subtests passed**（557.55s，exit 0；含 `tests/test_reports_archive.py` 6 项新门禁）。

分支清理（2026-12-16 首次）：删除已合并本地分支 10 个 `claude/rpe-*`、`docs/release-evidence-2.4`、`rpe-2.5-integration`；移除 `.claude/worktrees/rpe-*` 9 个工作树（D6a 测试环境在全量测试后移除）；保留 `main`、`archive/reports-2026-12`、`codex/rpe-2.4.1-sqlite`（外部 Codex worktree）与远端引用（未 push）。

分支清理（2026-12-16 后续）：本轮 feature 以官方身份 amend（`ac46fd7bb`）并 merge 入 `main`（`dee86bd00`）后推送 `origin/main`；关闭过期 PR #6 并删除远端 `docs/release-evidence-2.4`，本地删除 `claude/rpe-2-6-d4-d8-secondary-verification`、`codex/rpe-2.4.1-sqlite`（移除其外部 worktree）与 `archive/reports-2026-12` 分支（归档提交 `60874bee9` 由本地 tag `archive/reports-2026-12` 保留）；本地与远端均仅保留 `main`。

---

*未核验：本 TODO 由设计稿转换而来，估算为粗估；具体验收以各工作流实现时的测试与命令为准。外部写操作（PyPI 发布、reports 历史迁出、D8 启动）需在执行前再次确认。*
