# D6b-05 仓库瘦身方案（Q6，草案 → 已于 2026-12-16 执行）

- **执行状态（2026-12-16 更新）**：已获用户批准并执行；归档分支 `archive/reports-2026-12`、执行清单与验证结果见 [MIGRATION.md](MIGRATION.md) 与 [reports/ARCHIVE_INDEX.md](../ARCHIVE_INDEX.md)。以下“未执行”描述保留为起草时状态。
- **状态**：**仅方案与脚本草案；本轮未删除、未迁移、未 `git rm` 任何 tracked 文件，未改 Git 历史，未触碰 `dist/` 或任何 tracked wheel。**
- **依据**：TODO D6b-05（Q6：允许，保留索引与被引用报告；**实际迁移/删除历史文件前再次确认**）；设计稿 §4.3 D6b。C-57。
- **起草日期**：2026-12-16。
- **配套脚本草案**：[`draft_archive_reports.py`](draft_archive_reports.py)（只读生成迁移清单与命令草案；不执行删除/迁移）。

## 1. 现状测量（基于当前受控仓库）

| 指标 | 当前值 |
| :--- | ---: |
| 受控 `reports/` 文件 | 2,043（另有本次 D6b 新增的证据/更正/方案文件） |
| 受控 `reports/` 体积 | 约 32.3 MB |
| 受控 wheel | 15 个（`reports/v1.*/artifacts`、`releases`） |
| 受控 `.log` | 54 个 |
| 受控 `.xml` | 128 个 |
| 受控 JSON > 500 KB | 5 个（最大 `reports/v1.4.0/evidence/tests-summary.json` 2.3 MB；`reports/v1.6.0/evidence/observer-facts.json` 1.6 MB；`reports/v1.2.0/evidence/hermes-repeated-comparison.json` 0.8 MB；`reports/v1.7.0/evidence/comparison/*.json` 各 0.75 MB） |
| 顶层 `reports/` 分类目录 | 33 |
| 受控总文件（全仓） | 约 2,466（`reports/` 占 ~83%） |

## 2. 审计目标（执行后必须满足）

1. 受控 `reports/` 文件 **< 200**（按估算保留集约 100 个；以确认后实际清单为准）。
2. 保留 `reports/` 索引与被 README / 文档 / 文档链接引用的报告，所有活跃链接可达。
3. 其余历史证据迁至 archive 分支（orphan branch，推荐）和/或 GitHub Release 资产；迁移前在归档中保留索引映射（原路径 → 归档位置 + SHA-256）。
4. 停止跟踪 wheel、pytest 日志、>500 KB JSON 等二进制/大体积文件，并加入 `.gitignore` 防回流；sdist 保留 `exclude = ["/reports"]`（`pyproject.toml` 现有配置，不改）。
5. `git archive HEAD reports/release-2.4.1` 后受控 manifest 仍通过、`replay.py --help` 可运行，`reports/release-2.4.1/` 不被拆分或改写。
6. 不重写 Git 历史，不改旧证据字节；迁移只从主线索引移除（`git rm --cached`/删除工作区路径）并在归档中保留同样字节。

## 3. 迁移清单草案

### 3.1 保留（约 100 个受控文件，全部来自活跃引用）

- `reports/EVIDENCE_POLICY.md`
- `reports/direction-review-2026-12-16/`（TODO 与设计稿，2 个文件）
- `reports/repo-slimming-2026-12-16/`（本方案与脚本草案，2 个文件）
- `reports/release-2.4.1/`（完整受控证据包 + 本次新增更正/清单/replay 最小输入，约 65 个文件；**整体保留，不拆**）
- `reports/release-2.4.0/` 与 `reports/release-approval-2.4.0/`（小型中止/审批记录，约 12 个文件）
- `reports/v1.18.0/c3-multimodel-comparison/`（README、results.json、correction.json，3 个文件）
- `reports/v2.3.2/long-horizon-benchmark/`（README、5 份 results JSON、correction.json，7 个文件）
- `reports/v2.1.0/soak/`（README、soak-report.json，2 个文件）
- 被 README / CHANGELOG / docs/releases 1.x 直接链接的历史报告正文（约 20 个 `.md`，如 `reports/v1.0.0/1.0开发与验收报告.md`、`reports/v1.2.0/evidence/review/external-executor/README.md`、`reports/v1.15.3/1.15.3兼容与复验.md` 等）

具体清单由 `draft_archive_reports.py` 从 `git ls-files reports` 与活跃文档/代码引用扫描生成（默认只读输出 JSON 计划，不写仓库）。

### 3.2 迁出（预计约 1,900+ 个受控文件）

- 15 个 tracked wheel（`reports/v1.0.0/artifacts/`、`v1.1.0/artifacts/`、`v1.2.0/artifacts/`、`v1.3.0/artifacts/`、`v1.4.0/artifacts/`、`v1.5.0/artifacts/`、`v1.14.0/release/`、`v1.15.0–v1.15.3/release/`）。
- 54 个 `.log`、128 个 `.xml`、5 个 >500 KB JSON。
- 未被引用的历史报告目录主体（`v1.2.0`、`v1.7.0`、`v1.15.0`、`v1.10.0`、`v1.13.0–v1.14.0`、`v1.8.0`、`v1.9.0`、`v1.11.0`、`v1.15.1`、`v1.1.0`、`v1.6.0`、`audit-2026-10-13`、`v1.3.0`、`v1.4.0`、`v1.5.0`、`v1.16.0` 等目录中的其余证据文件，仅保留 §3.1 直接引用的正文）。
- 其他未被引用的小目录（`design-trace-2026-10-14`、`design-alignment-2026-10-15-v1.10`、`direction-review-2026-10-15`、`reports/cold_skill_test.json` 等，按脚本扫描结果决定；若保留成本低可留在索引中）。

### 3.3 归档载体（推荐组合）

1. **Git orphan 分支 `archive/reports-2026-12`**（推荐且有字节级保障）：
   - 从当前主线树创建 orphan 分支（或直接在分支上保留完整 `reports/` 树），提交信息记录来源 commit；
   - 主线随后在单独提交中 `git rm -r --cached` 并删除迁出路径，同时新增 `reports/ARCHIVE_INDEX.md` 记录 `原路径 → archive 分支 @ commit → SHA-256`；
   - 不重写主线历史；旧 blob 仍在主线历史可达（直到用户另行决定是否裁剪历史）。
2. **GitHub Release 资产（可选、面向外部用户）**：打包 `reports-archive-2026-12.tar.gz` + `SHA256SUMS` 作为非正式发布资产；需 Q2/发布凭证人工确认，本轮不做任何上传。
3. 迁移命令草案由脚本 `--emit-commands` 输出，主线应在**用户确认后**、Wave 3 合并完成后的独立提交中执行；不得使用 `git filter-repo`/`filter-branch` 改写历史。

## 4. 脚本草案

`draft_archive_reports.py` 仅使用标准库与 `git ls-files`：

```sh
python reports/repo-slimming-2026-12-16/draft_archive_reports.py --plan-out /tmp/reports-plan.json
python reports/repo-slimming-2026-12-16/draft_archive_reports.py --emit-commands
```

- 输出保留/迁出清单、体积统计、`reports/ARCHIVE_INDEX.md` 骨架与需人工审阅的 `git rm --cached`、`git checkout --orphan`、`git commit` 命令模板。
- **脚本没有删除/移动/提交实现**；不会运行 `git rm`、`git reset`、`git filter-*` 或写 `.gitignore`。确认后在主线另写受审执行脚本或人工执行。

## 5. 风险与缓解

| 风险 | 影响 | 缓解 |
| :--- | :--- | :--- |
| 历史报告互相引用被移出后链接失效 | 追溯体验下降 | 保留正文引用链；在 `ARCHIVE_INDEX.md` 记录路径映射；旧报告中的相对链接本就指向历史路径，归档分支保留完整树 |
| `reports/release-2.4.1` 被误动 | 违反 append-only / 证据不可复验 | 列为固定保留前缀；迁移后 `verify_controlled.py` 与 `git archive` 验收必跑；不修改旧 manifest |
| Git 历史仍包含大 blob，clone 体积不降 | 瘦身目标只解决“受控文件数/检出体积” | 明确不在本轮重写历史；若用户要求缩小 `.git`，需单独确认 shallow/重写方案 |
| wheel/大 JSON/日志回流 | 审计目标反弹 | 迁移同提交更新 `.gitignore`：`*.whl`（仅 `reports/**`）、`reports/**/*.log`、`reports/**/*.xml` 及大 JSON 规则；CI 可加受控 reports 数量/体积门禁 |
| 活跃文档/测试仍引用被移文件 | 死链或测试失败 | 保留集由扫描实时计算；迁移后运行文档一致性测试 + 死链扫描；只移动明确未引用项 |
| 与 D7b（发行追溯/`dist/`）冲突 | 合并冲突/重复执行 | 本方案不改 `dist/`、release.yml；`dist/` 与发行资产由 D7b 处理，D6b-05 只处理 `reports/` |
| 历史日志含本机路径/个人信息 | 公开归档泄露 | 归档前扫描 `/Users/` 与凭据模式；归档分支与 Release 资产由用户确认后再公开；必要时仅内部 Git 分支保留 |
| 误删被引用报告导致 README 死链 | 验收失败 | 保留集覆盖所有 README/文档/代码引用；迁移前输出差异清单供人工复核 |

## 6. 待用户确认点（Q6 二次确认）

1. 是否批准在 Wave 3 合并后执行 `reports/` 迁出（主线保留 <200 受控文件）？
2. 归档载体选 **orphan 分支为主 + Release 资产可选**，还是仅 Release 资产/仅外部存储？
3. 是否明确不重写 Git 历史（默认不重写；若要缩小 clone 体积需另行批准）？
4. `dist/` 陈旧构建物由 D7b 清理（不在本方案执行）是否接受？
5. 历史日志含本机路径，归档公开范围是否仅限仓库协作者（内部分支）？
