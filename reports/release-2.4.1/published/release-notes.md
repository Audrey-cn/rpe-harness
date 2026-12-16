RPE 可根据宿主选定的文件和用户指令生成 CSV 去重或 JSON 格式化提案。审批前可核对原件、参数和预览，交付后可用 `host show` 复核当前文件。

- CSV 支持按单键或复合键保留首条，JSON 支持压缩和排版。提案、确认和执行仍为独立步骤。
- 加强执行版本和来源核对，修复多进程首次打开共享数据库的锁竞争及 Hermes 退出时的进程身份登记问题。
- 修复 POSIX 只读路径检查可能提前释放 SQLite 文件锁的问题。保留 `v2.4.0` 标签供追溯，该版本未通过 Linux 发行检查，未发布安装包。升级无法修复已有的数据库损坏。
- Host 保持 `rpe.host/v1`，提供 `capabilities.contract_readiness`，支持 MCP stdio。Python 版本要求为 `>=3.10`。运行时依赖仍为 `cloudpickle>=3,<4` 和 `openpyxl>=3.1.5,<3.2`。

## 升级与回退

本次没有破坏性数据库结构迁移。升级前请结清待审批和执行中的任务，暂停写入，用 SQLite Backup API 保存并验证独立快照，同时保留工作区、原件、产物和路径。

**回退到原发行版 v2.3.2 必须使用升级前快照。** 原版无法验证新版审批摘要，本次验证的 3 项新提案均无法由原版回读。在独立路径恢复旧库，保留升级后的数据库和产物以便继续读取新增任务。快照只包含升级前的数据。

同样标为 2.3.2 的后续集成修订 `e8dd019fb16c43fe750ee9ac23054a6cf5650bdc` 与本版可互读此次测试的已完成任务。旧端缺少实时业务复核字段，请勿让旧端接管待执行提案。

**Upgrade notice** · Back up SQLite and retain the workspace and artifacts before upgrading. The public v2.3.2 build cannot validate newer approval summaries. To downgrade, restore a separate pre-upgrade snapshot and retain the upgraded database for newer tasks. This update does not repair existing database damage.

[Host CLI 与 Python 示例](https://github.com/Audrey-cn/rpe-harness/blob/db60cffb6fbe48f69d8e85e884440083eb441914/docs/host-selected-delivery.md) · [Hermes 本地命令](https://github.com/Audrey-cn/rpe-harness/blob/db60cffb6fbe48f69d8e85e884440083eb441914/docs/hermes-delivery.md)

## 发行来源与校验

正式标签 `v2.4.1` 对应提交 [`db60cffb6fbe48f69d8e85e884440083eb441914`](https://github.com/Audrey-cn/rpe-harness/commit/db60cffb6fbe48f69d8e85e884440083eb441914)。

[跨平台 CI](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960260677) · [发行演练](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960258742) · [主线 CI](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960632382) · [正式构建](https://github.com/Audrey-cn/rpe-harness/actions/runs/48960897713)

| 发行文件 | SHA-256 |
| --- | --- |
| [rpe_harness-2.4.1-py3-none-any.whl](https://github.com/Audrey-cn/rpe-harness/releases/download/v2.4.1/rpe_harness-2.4.1-py3-none-any.whl) | `a82d9ab77cae14745c3e2c0dd7d82aeb4c9fe4737f0de2f676cbbff3f31ba42e` |
| [rpe_harness-2.4.1.tar.gz](https://github.com/Audrey-cn/rpe-harness/releases/download/v2.4.1/rpe_harness-2.4.1.tar.gz) | `6cc4e76a462d47e638a0312ff989c75c86a5a0c736ebdf0e1d270ad7ee7a6b6e` |

将 [SHA256SUMS](https://github.com/Audrey-cn/rpe-harness/releases/download/v2.4.1/SHA256SUMS) 与两个包下载至同一目录后，运行 `shasum -a 256 -c SHA256SUMS` 校验。

[完整变更](https://github.com/Audrey-cn/rpe-harness/compare/v2.3.2...v2.4.1) · [PR #3](https://github.com/Audrey-cn/rpe-harness/pull/3) · [PR #4](https://github.com/Audrey-cn/rpe-harness/pull/4)
