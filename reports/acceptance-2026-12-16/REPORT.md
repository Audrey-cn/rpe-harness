# RPE-Harness 2.5 / 2.6 与 D6b-05 验收报告（2026-12-16）

- **范围**：设计稿（[多角色质量审查与后续优化方向设计稿](../direction-review-2026-12-16/多角色质量审查与后续优化方向设计稿.md)）→ TODO 的 Wave 1–3；用户 2026-12-16 批准的 D6b-05 reports 历史瘦身迁移；本地分支清理与合并；最终全量测试。
- **最终分支**：`main`（本地）；代码/迁移与最终全量测试提交 `46adac5bb`，本报告与 TODO 台账回写为后续文档提交；归档分支 `archive/reports-2026-12`（本机 orphan，不推送）。
- **状态**：本地可验证项全部通过；未 push、未开 PR、未发布 PyPI/GitHub Release 资产；外部/实机项明确列为未验证（见 §6）。

## 1. 2.5 / 2.6 工作流交付汇总

| 工作流 | 状态 | 合并到集成线 | 最终落地要点 |
| :--- | :--- | :--- | :--- |
| D1 定位统一与「声明=实现」 | [x] | `c2131b5fb`（分支 `8ee00380a`） | 中英 README 定位、证据策略、文档一致性测试 9 项 |
| D2 信任边界 fail-closed | [x] | `3f5ee6022`，回归修复 `10d6f7fd2` | Hermes 沙箱禁止写主账本/wal/leases、inbox 配对码+CSRF+owner、handoff 撤销旧批准、legacy serve 写接口默认关闭；新测试 39 项 |
| D3 首次成功路径 | [x] | `3716359f9` | capabilities 元数据与平台就绪、MCP 结构化错误、host 路径/退出码、inbox 本地化、DSH 适配；47 项定向测试 |
| D4 可靠性与升级运维核心 | [x] | `009ccf08a` | doctor/snapshot、`user_version` 水位、Windows B 支 fail-closed、CSV/XLSX 预算、执行租约、瞬态错误可重试；46 项新测试 |
| D6a CI 门禁与发布供应链 | [x] | `30dbf6607` | 全量 pytest 矩阵 3.11–3.14、build-smoke、OIDC Trusted Publishing 就绪、SHA256SUMS、权限最小化、ruff/pytest-timeout/filterwarnings |
| D7a 导入方向与字节向量 | [x] | `98dc7753d` | 导入方向 gate（53 条基线、只减不增）、44 项 canonical 向量 |
| D5 契约 SDK 与适配器分发 | [x] | `aac28c8c1` | `option_schema`、`FakeContractHost`、可安装示例包、wheel 清单边界断言、DSH/Hermes 分发文档；53 项测试 |
| D7b 产品表面收敛与兼容治理 | [x] | `d21c1d25b` | 22 个子命令分组（6 稳定 / 16 实验）+ help 快照、legacy serve 标记、兼容/发布流程文档 |
| D6b 证据传播、文档最小集与仓库瘦身 | [x] | `fbc874272` + `46adac5bb` | append-only 更正记录、受控 manifest 可复验、中英文档最小集、CONTRIBUTING/SECURITY/CHANGELOG；D6b-05 见 §2 |
| D8 预登记（仅文档） | [x] D8-02..04 | `42a27744e` | [PREREGISTRATION.md](../preregistration-2026-12-16/PREREGISTRATION.md)：实验 A/B1/B2/C 假设、样本量、终点、停止条件；未启动任何实验 |
| D4-06 Windows A 支 | [ ] | — | Q4 默认推迟，未实施（需要 Windows 实机/CI 验证） |
| D8-01 / D8-05 MCSI 纪律与启动门 | [ ] | — | 需 Q7c 批准预算/时间盒后实施；本轮未批不启动 |
| G3-01..06 3.0 条件性合并 | [ ] | — | 依赖 Q1 与 D8 结果，不在 2.5/2.6 实施 |

各线定向测试、合并后回归与 Wave 1–3 全量结果记录在 [TODO 台账](../direction-review-2026-12-16/TODO.md) §7；Wave 3 合并后全量基线为 3709 passed / 51 skipped（HEAD `3333defce`，干净 HOME）。

## 2. D6b-05 reports 历史瘦身迁移（本次执行）

授权：用户 2026-12-16 明确批准。详细执行记录见 [MIGRATION.md](../repo-slimming-2026-12-16/MIGRATION.md)，完整映射见 [ARCHIVE_INDEX.md](../ARCHIVE_INDEX.md)。

| 指标 | 迁移前 | 最终（main + 本报告） |
| :--- | ---: | ---: |
| 受控 `reports/` 文件 | 2,070 | 122（119 保留 + 索引 + 执行记录 + 本报告） |
| 迁出归档 | — | 1,951 个文件 / 31,552,636 字节（30.1 MiB） |
| 受控 wheel / XML / >500 KB 文件 | 15 / 128 / 6 | 0 / 0 / 0 |
| 受控 `.log` | 54 | 7（固定证据包白名单） |

- **归档载体**：本机 orphan 分支 `archive/reports-2026-12` @ `60874bee91dcd785b48349659c34080bd41dde0f`；根含源提交的 `.gitattributes` 与完整 `reports/` 树。`archive/reports-2026-12:reports` == `4ad679396:reports` == `cb15beeaa89568b18404097d374dd13c0faee86e`（逐路径 blob 与 mode 相同，共 2,070 文件）。
- **未改写历史 / 未改旧证据字节**：主线迁移提交为 `27bbc0f94`（合并 `46adac5bb`），旧历史仍可由 `4ad679396` 访问；保留的既有受控文件除 3 个显式更新的文档（`EVIDENCE_POLICY.md`、`PROPOSAL.md`、`draft_archive_reports.py`）外 SHA-256 全部不变。未使用 `filter-repo`/`filter-branch`/graft/replace。
- **索引校验**：`reports/ARCHIVE_INDEX.md` 共 1,951 条 `路径 → SHA-256`，与 `4ad679396:reports − HEAD:reports` 集合完全相等、无重复/缺失；文件 264,499 字节（<500 KB）。归档树逐路径 SHA-256 与索引全部一致。
- **受控证据复验**：
  - 工作区：`verify_controlled.py` → `OK: 55 controlled files verified; 2/2 optional local logs present`；`shasum -a 256 -c evidence.controlled.sha256` → 55 项 OK。
  - 干净 `git archive HEAD reports/release-2.4.1` 解包：56 个文件（无 ignored local logs），`verify_controlled.py` → `OK: 55 controlled files verified; 0/2 optional local logs present`；`replay/replay.py --help` → `usage: replay.py [-h] --base BASE [--uaek UAEK] [--preflight]`。
- **防回流**：`.gitignore` 增加 `reports/**/*.whl`、`reports/**/*.log`、`reports/**/*.xml` 与 5 个已知大 JSON 精确路径；`git ls-files -ci --exclude-standard reports` 仅返回 7 个白名单日志；sdist `exclude = ["/reports"]` 由测试断言。
- **新门禁**：`tests/test_reports_archive.py`（6 项）覆盖 <200 预算、禁止文件类型、日志白名单、忽略规则、sdist 配置、索引完整性、归档分支逐字节/孤儿校验（浅克隆 CI 显式 skip）以及 tracked Markdown 指向 `reports/` 的链接可达。
- **文档**：新增 README 中英文归档索引入口；更新 `EVIDENCE_POLICY.md`（规则 7）、`docs/release-process.md`、`docs/release-boundaries.md`、`CHANGELOG.md`、`CONTRIBUTING.md`、`SECURITY.md`、`docs/superpowers/README.md`（历史计划原文保留，路径指向归档索引）。
- **隐私扫描**：归档前 tracked reports 中 275 个文件含 `/Users/audrey`（276 个含 `/Users/<name>`），未发现 `ghp_`/`github_pat_`/`sk-`/私钥；5 个通用 `api_key/token/secret/password=` 正则命中经核验为测试占位值或本地临时 UUID。归档分支仅在本机，不得未经审阅 push 或公开。
- **未纳入归档/未改动**：本机被 `.gitignore` 忽略的未跟踪材料（uaek 本地大目录、engineering-stress 非受控文件、`delivery-stage-2026-12-12/`、`selected-delivery-2026-12-12/`、`full*.log`、`dist/`）均未删除、未纳入版本控制。
- **已知限制**：保留的历史报告正文中指向迁出证据的相对链接只在归档分支可解析（旧证据字节不可改写）；`docs/delivery-stage-todo.md` 指向被忽略本机材料的链接在干净检出中原本就不可达；历史计划中旧路径按原样保留并在 `docs/superpowers/README.md` 指向归档索引。

## 3. 分支清理与合并

- `main` 本地 fast-forward：`08f3dce19` → `46adac5bb`（含 Wave 1–3、D8 预登记与 D6b-05，50 个提交）；`origin/main` 仍为 `08f3dce19`，未 push。
- 已删除的已合并本地分支：10 个 `claude/rpe-*` 工作流/迁移分支、`docs/release-evidence-2.4`（提交 `64d9906aa` 已可从 main 到达）、`rpe-2.5-integration`。
- 已移除的 worktree：9 个 `.claude/worktrees/rpe-*`（D1/D2/D3/D4/D7a/D5/D6b/D7b 统一清理；D6a 提供最终全量测试环境，于测试结束后移除）。
- 保留：`main`、`archive/reports-2026-12`（归档索引载体）、`codex/rpe-2.4.1-sqlite` 及其外部 `~/.codex/worktrees/` 工作树（Codex 宿主 worktree，未触碰）；远端引用未变。
- 未执行：`git push`、PR 创建、PyPI/TestPyPI 发布、GitHub Release 资产、删除远端分支。

## 4. 测试与校验结果

### 4.1 定向测试（迁移与合并后）

```sh
pytest -p no:cacheprovider -q tests/test_reports_archive.py tests/test_evidence_append_only.py tests/test_docs_consistency.py tests/test_surface_compat.py tests/test_ci_coverage.py tests/test_readme_examples.py tests/test_build_smoke.py
```

结果：**54 passed**（5.84s）。`ruff check tests/test_reports_archive.py` → All checks passed；迁移后 `ruff check src tests scripts integrations examples` → All checks passed。

### 4.2 最终全量测试（仅此一次）

命令（干净 HOME，Python 3.14.7 测试环境，HEAD `46adac5bb`）：

```sh
HOME=/private/tmp/rpe-clean-home-final-20261216 PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 \
  .claude/worktrees/rpe-2-5-d6a-ci-gates-582c2c/.venv/bin/python -m pytest -p no:cacheprovider -q tests
```

结果：**3715 passed, 51 skipped, 3 subtests passed**（557.55s，exit 0；3715 = 原 3709 + 新增归档门禁 6 项），无失败、无未解释 skip。

## 5. 验收判定

- D6b-05：受控 `reports/` 122 < 200；被 README/docs/tests 引用的报告全部可达；受控证据 `git archive` 后 55 项 manifest 通过且 `replay.py --help` 可运行；旧历史/旧证据哈希未变（保留文件逐字节核验）；归档分支与索引逐路径校验通过。**满足。**
- D6b-06：报告附保留/迁出清单（ARCHIVE_INDEX + MIGRATION）与全部命令及输出；README 零死链由 `test_docs_consistency.py` + `test_reports_archive.py` 覆盖；CONTRIBUTING 快速子集命令已更新（新机器实跑未验证）；受控 reports <200 达成。**本地可验证部分满足；新机器/Linux/Windows/CI 实跑未验证。**
- 2.5/2.6 本地可验证退出条件：各工作流定向测试与最终全量测试通过；外部依赖项见 §6。**本地部分通过。**

## 6. 未验证项与残留风险

1. **GitHub Actions 实际运行**：`.github/workflows/ci.yml` / `release.yml` 只在本地做结构测试，未触发远端 CI；PyPI/TestPyPI OIDC Trusted Publishing 未配置/未发布。
2. **平台实机**：Linux（bwrap）与 Windows 实机测试未运行；macOS 本机全量测试在干净 HOME 下通过，真实 `$HOME` 下 Hermes 沙箱相关测试可能因本机已安装 Hermes 运行时失败（环境既有、已在文档披露）。
3. **外部采用验证**：外部插件作者按 `docs/contract-plugin-sdk.md` 完成首插件的小样本验证未进行；外部宿主/用户小样本未验证。
4. **D8 实验**：未启动（需 Q7c 批准预算/时间盒）；未产生任何实验结果，不更新任何中心主张。
5. **D4-06 Windows A 支**：未实施（Q4 默认推迟）；Windows 仍为 B 支 fail-closed。
6. **归档分支公开风险**：`archive/reports-2026-12` 含历史本机路径，仅本机保存；若未来要 push 或制作 Release 资产，需先审阅/脱敏并获用户确认。
7. **sdist/wheel 构建冒烟**：本轮未在本地运行 `python -m build`/`scripts/build_smoke.py`（CI build-smoke job 设计覆盖）；`dist/` 陈旧本地构建物未触碰。
8. **历史报告内部相对链接**：见 §2 已知限制；不修改旧证据字节。
9. **被忽略本机材料的链接**：`docs/delivery-stage-todo.md`、`scripts/compare_selected_delivery.py` 指向未跟踪本机目录，干净检出本就不可达，本轮未改变。

---

*报告生成：2026-12-16；证据：迁移提交 `27bbc0f94` / `1552e8dba`，合并 `46adac5bb`，归档 `archive/reports-2026-12` @ `60874bee91dcd785b48349659c34080bd41dde0f`；完整映射见 [ARCHIVE_INDEX.md](../ARCHIVE_INDEX.md)，命令与输出见 [MIGRATION.md](../repo-slimming-2026-12-16/MIGRATION.md)。*
