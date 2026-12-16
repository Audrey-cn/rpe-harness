# RPE 2.4.1 发行验收 · 2026-12-12

[GitHub Release v2.4.1](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.4.1) 已于北京时间 18:03:34 发布。来源提交 `db60cffb6fbe48f69d8e85e884440083eb441914`。保留 `v2.4.0` 原标签，不覆盖旧资产，不上传 PyPI，不改动下游项目。

## 本次修复和验收

- [x] [2.4.0 的中止记录](../release-2.4.0/README.md)保留两项写入失败和原提交。故障发生在 CI 临时库，未据此推断用户库状态。
- [x] 使用独立解释器在 SQLite 写事务内争取独占锁。原逻辑在 WAL 和 DELETE 两种模式下均[提前失去互斥](before.log)。改用已验证的父目录检查文件元数据，移除资产目录重复的打开与关闭。读取期间拒绝另一个写入者，事务结束后允许获取。参见 [SQLite 文件锁说明](https://www.sqlite.org/howtocorrupt.html)和[62 项选测](focused.log)。
- [x] [工程材料复跑](replay/README.md)通过 24 批 144 项，基线与候选各 72 项。共享库 3 批 18 项符合预期，其中 3 项注入故障，15 项正常交付。计时受同时运行的回归影响，仅核验正确性。使用模拟审批，未计入 20 项自然工单。
- [x] [两仓交付](joint/results.json)通过 6 个场景，12 次独立确认，10 项错误迁移全部拒绝。RPE 三组结果分别为 22、27、12 行，另一仓为 14、22、9 行。工作树包含本次改动，区别于冻结语料的压测。
- [x] 首次[全量回归](full.log)暴露测试宿主发布空 PID 文件的竞态。只修改测试，写入后在同目录原子替换。[5 例复验](pid-focused.log)通过。载有运行时代码的 [wheel 摘要](candidate-SHA256SUMS)与[第一版](first/SHA256SUMS)相同，源码包只变更了测试脚本。
- [x] [跨平台 PR](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960260677) 4/4 通过，Linux 3.11 和 3.12 核心测试均纳入执行选择用例。[分项结果](pr-metrics.json)保留排除及跳过项。[候选分支发行演练](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960258742) 730 项通过，构建、Twine 严格检查通过，未上传资产。

- [x] 修复后的[独立全量回归](full-final.log)使用 macOS arm64、CPython 3.14.7 和 5 个按文件分配的 pytest 进程。3,485 项通过，另有 3 项子测试通过，1 项 Linux 专用例跳过，1 条多线程进程使用 fork 的弃用警告。
- [x] [PR #4](https://github.com/Audrey-cn/rpe-harness/pull/4) 的最后提交 `764d7d9bbee8456bba29d0063c586b04bf8256e1` 已合入 [主线提交](https://github.com/Audrey-cn/rpe-harness/commit/db60cffb6fbe48f69d8e85e884440083eb441914)。两者目录树相同，均为 `b9851afb0c529ad03c1afbb96d93087cc5a5cc63`。从主线提交导出的干净源码[重建并严格检查](rebuild.log)，wheel 和源码包均与候选逐字节一致。

## 兼容性与限制

- [x] 用两个 2.3.2 来源分别与本次候选进行[双向读写检查](compat/compat.json)。每种组合涉及 5 次独立执行。10 次均拒绝提前执行和不可信确认，确认后执行前未产生文件。完整性检查通过，未发现外键错误。既有集成修订可双向读取测试的已完成任务，旧端不显示实时业务复核。
- [x] [单独恢复演练](compat/restore.json)通过。原版 `v2.3.2` 对 3 项新提案反向读取失败，这是批准时已列明的限制。升级前结清在途操作，停写并使用 SQLite Backup API 创建独立快照，核验快照、保留原件与产物。若退回原发行版，在独立路径恢复历史快照，升级后新增任务保留在新库中。此次使用一次性测试库，未接入用户生产库。

## 正式发布与回验

- [x] [主线 CI](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960632382) 全部 4 项通过。[矩阵](main-metrics.json)分别列出 Windows、macOS 和两个 Linux 环境的选测、跳过与排除数量。各平台测试范围重叠。
- [x] 核实仓库未配置 PyPI 上传令牌、发行任务未使用环境密钥、原标签未移动、新标签和新发行未占用，再从已核准的主线创建 `v2.4.1`。[标签与来源](public-refs.txt)
- [x] [正式发行工作流](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960897713) 730 项通过，构建和严格检查通过。[工作流输出](published/channel.txt)明确跳过 PyPI。未执行可选的自托管清单核查。
- [x] 将[发行说明](published/release-notes.md)与 [SHA256SUMS](published/SHA256SUMS) 附到 GitHub Release，检查公开正文并再次下载三个文件。[校验记录](published/verified.json)显示两份包与候选逐字节一致，核对了 112 个 Python 模块和 389 个源码包文件。
- [x] 使用 GitHub 下载的 wheel 在临时环境安装，验证依赖、Host、MCP、独立确认和执行。使用源码包中的 DSH 适配器和已安装的 wheel [完成跨宿主测试](published/dsh.log)。[正式包读写复验](published/compat.json)与[快照恢复](published/restore.json)复现前述兼容结论。双向互读检查按预期返回 2，仅因原版 2.3.2 无法读取新版摘要。快照恢复返回 0。
