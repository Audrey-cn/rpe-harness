# D6b-05 执行记录：reports 历史瘦身迁移（2026-12-16）

- **授权**：用户于 2026-12-16 明确批准执行 D6b-05 的 reports 历史瘦身迁移（Q6 二次确认）。
- **状态**：已执行；归档分支为本机 orphan 分支，未 push、未发布 GitHub Release 资产；未改写任何 Git 历史。
- **方案**：[PROPOSAL.md](PROPOSAL.md)（原文保留；其“未执行”描述为起草时状态）。
- **索引**：[reports/ARCHIVE_INDEX.md](../ARCHIVE_INDEX.md)（完整 `路径 → SHA-256` 映射）。
- **执行分支 / 提交**：`claude/rpe-2-6-d6b-05-reports-slim` → 合入 `rpe-2.5-integration`；迁移提交 `27bbc0f94`。
- **归档分支 / 提交**：`archive/reports-2026-12` = `60874bee91dcd785b48349659c34080bd41dde0f`（orphan，无父提交）。
- **快照来源**：`rpe-2.5-integration` @ `4ad6793960caa69a9abe4254424d11c6ea6ddf2f`（`4ad679396`）的完整 `reports/` 树。

## 1. 前后清单

| 指标 | 迁移前 | 迁移后（迁移提交） | 最终（含本记录与验收报告） |
| :--- | ---: | ---: | ---: |
| 受控 `reports/` 文件 | 2,070 | 120 | 122 |
| 迁出（归档）文件 | — | 1,951（31,552,636 字节 / 30.1 MiB） | 同左 |
| 保留的既有受控文件 | — | 119 | 119 |
| 新增索引 / 记录 / 验收文件 | — | 1（`ARCHIVE_INDEX.md`） | 3 |
| 受控 wheel | 15 | 0 | 0 |
| 受控 `.xml` | 128 | 0 | 0 |
| 受控 `.log` | 54 | 7（仅固定证据包内） | 7 |
| 受控 >500 KB 文件 | 6（5 JSON + 1 log） | 0 | 0 |

迁出组成：JSON 1,042、CSV 359、XML 128、Python 114、XLSX 97、TXT 82、Markdown 60、log 47、wheel 15、无后缀 3、`.sha256` 3、`.jsonl` 1。

保留原则（实际清单以 `reports/ARCHIVE_INDEX.md` 与 git 树为准）：

1. 固定证据包完整保留：`reports/release-2.4.1/`（56 个受控文件，含 55 项 controlled manifest）、`reports/release-2.4.0/`、`reports/release-approval-2.4.0/`、`reports/v1.18.0/c3-multimodel-comparison/`、`reports/v2.3.2/long-horizon-benchmark/`、`reports/v2.1.0/soak/`。
2. 活跃文档 / 测试 / 脚本引用：README 中英文、CHANGELOG、docs、integrations、tests 中解析得到的报告正文（如 1.0–1.15.3 验收报告、`v1.15.3兼容与复验.md`、`v1.2.0/evidence/review/external-executor/README.md` 及其 Markdown 引用链）。
3. 2.5/2.6 当前工作文件：`direction-review-2026-12-16/`、`preregistration-2026-12-16/`、`repo-slimming-2026-12-16/`、`engineering-stress-2026-12-12/`（6 个受控文件）、`uaek-joint-acceptance/prospective-engineering-20/`（3 个受控文件）、`EVIDENCE_POLICY.md`、`cold_skill_test.json`。
4. 已忽略的本机未跟踪材料（`reports/uaek-joint-acceptance/*` 其余文件、`reports/engineering-stress-2026-12-12/` 其余文件、`reports/delivery-stage-2026-12-12/`、`reports/selected-delivery-2026-12-12/`、`full*.log` 等）未纳入归档、未改动、未删除。

## 2. 归档载体与恢复

- `archive/reports-2026-12` 为无父提交的 orphan 分支；根树由 `.gitattributes`（与 `4ad679396:.gitattributes` 字节相同，保留旧报告的字节/空白规则）和 `reports/` 子树组成。
- `archive/reports-2026-12:reports` 的树对象为 `cb15beeaa89568b18404097d374dd13c0faee86e`，与 `4ad679396:reports` 完全相同（逐路径 blob 哈希与 mode 一致，共 2,070 个文件）。
- 恢复命令：

```sh
git show archive/reports-2026-12:reports/v1.2.0/evidence/hermes-repeated-comparison.json
git worktree add ../rpe-reports-archive archive/reports-2026-12
git worktree remove ../rpe-reports-archive
```

- 归档分支仅存在于本机：`git for-each-ref refs/remotes` 无 archive 引用；`origin/main`、`origin/docs/release-evidence-2.4` 未变化。任何 push 或 Release 资产发布需另行确认。
- 扫描结果（归档前 tracked reports）：275 个文件含 `/Users/audrey`（276 个含 `/Users/<name>`），`ghp_`/`github_pat_`/`sk-`/私钥均 0 命中；5 个文件命中通用 `api_key/token/secret/password=` 正则，核验为测试占位值或本地临时 UUID，未发现真实凭据。归档含历史本机路径，**不得未经审阅 push 或公开**。

## 3. 已执行校验与结果

| 校验 | 命令 | 结果 |
| :--- | :--- | :--- |
| 归档树逐字节一致 | `git rev-parse archive/reports-2026-12:reports` / `git rev-parse 4ad679396:reports` | 均为 `cb15be...`；全树 `ls-tree` 2,070 项一致 |
| 索引完整性 | 解析 `reports/ARCHIVE_INDEX.md`（1,951 行）与 `4ad679396..HEAD` 差集 | 1951 条映射与迁出集合完全相等，无重复/缺失；文件 258 KB（<500 KB） |
| 保留文件字节 | 将每个保留文件工作区 SHA-256 与 `4ad679396:<path>` 对比 | 除显式更新的 3 个文档（`EVIDENCE_POLICY.md`、`PROPOSAL.md`、`draft_archive_reports.py`）外全部一致 |
| 归档分支形态 | `git rev-list --parents -n 1 archive/reports-2026-12`；`git ls-tree --name-only archive/reports-2026-12` | 无父提交；根含 `.gitattributes`、`reports` |
| 受控 manifest | `python reports/release-2.4.1/verify_controlled.py`；`shasum -a 256 -c evidence.controlled.sha256` | `OK: 55 controlled files verified; 2/2 optional local logs present`；55 项 OK |
| 干净 `git archive` 复验 | `git archive HEAD reports/release-2.4.1 \| tar -x` 后在解包目录运行 `verify_controlled.py`、`shasum -c`、`replay/replay.py --help` | 56 个文件；`OK: 55 controlled files verified; 0/2 optional local logs present`；55 项 OK；`usage: replay.py ...` 可运行 |
| 目标测试 | `pytest -p no:cacheprovider -q tests/test_reports_archive.py tests/test_evidence_append_only.py tests/test_docs_consistency.py tests/test_surface_compat.py tests/test_ci_coverage.py tests/test_readme_examples.py tests/test_build_smoke.py` | 54 passed |
| Ruff | `ruff check tests/test_reports_archive.py` | All checks passed |

### 防回流与门禁

- `.gitignore` 新增：`reports/**/*.whl`、`reports/**/*.log`、`reports/**/*.xml` 与 5 个已知 >500 KB JSON 的精确路径；`dist/` 及既有 `engineering-stress` / `uaek` 例外规则保持不变。
- `git ls-files -ci --exclude-standard reports` 仅返回固定证据包内 7 个保留日志（`release-2.4.1/` 6 个 + `release-2.4.0/main-strict.log`）。
- 新增 `tests/test_reports_archive.py`：校验受控文件 <200、无 wheel/XML/超 500 KB 文件、日志白名单、忽略规则、sdist `exclude = ["/reports"]`、索引映射、归档分支逐字节校验（本地无分支时显式 skip，适配浅克隆 CI）以及 tracked Markdown 指向 `reports/` 的链接可达。

## 4. 已知限制与未验证项

- 历史报告正文内指向迁出证据的相对链接在主线不再解析（旧证据字节不可改写）；完整树在归档分支，`docs/superpowers/` 历史计划按原样保留并在 `docs/superpowers/README.md` 指向归档索引。活跃文档（README/CHANGELOG/docs 等）的链接测试全部通过。
- `docs/delivery-stage-todo.md` 与 `scripts/compare_selected_delivery.py` 指向被 `.gitignore` 忽略的本机工作材料；这些链接在干净检出中本来就不可达，本次未改动、未引入。
- 未验证：Linux / Windows 实机检出与测试、GitHub Actions 实际运行、远端 push/Release 资产发布（均未执行，等待另行确认）。
- `reports/repo-slimming-2026-12-16/draft_archive_reports.py` 已标记为被取代的草案（其引用扫描不完整，未用于本次实际迁移）。
