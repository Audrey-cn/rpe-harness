# 发行边界与适配器分发时间表（C-03 / C-52）

本页记录 2.6 发布边界决策（Q2/Q3 默认值）与后续 2.7/3.0 的时间表，供发布、
插件作者与宿主适配器维护者共同遵守。

## 1. 2.6 wheel 边界

- `pyproject.toml` 的 `[tool.hatch.build.targets.wheel] packages = ["src/rpe_harness"]`：wheel 包含核心模块以及 `experiments/`、`integrations/`、`evolution/`、`assets/` 私有子包。
- 对外承诺的公开面仅包括：README/文档描述的 `HostAPI`/CLI/MCP/capabilities 能力自描述，以及 `rpe.contract/v1` SDK（`rpe_harness.contract_sdk`、`rpe_harness.contract_testing`）。`experiments`、`integrations`、`evolution`、`assets` 均为私有子包，不提供兼容性保证。
- CI 断言 wheel 清单与包内容（`scripts/build_smoke.py` 的 `check_wheel_boundary` 在 build-smoke job 中对实际 wheel 运行；`tests/test_wheel_boundary.py` 对源码树运行同一约束）：wheel 不含顶层 `experiments` 包、`rpe_harness/__init__.py` 不导出 experiments 符号、`experiments/__init__.py` 保留弃用说明、且 wheel 内除基线外没有新的 `rpe_harness.experiments` 引用。

## 2. `experiments` 私有子包：2.6 保留 + 弃用

- **2.6**：`experiments` 作为私有子包保留在 wheel 中，但标记为弃用（见 `src/rpe_harness/experiments/__init__.py`）。任何 `rpe_harness.experiments` 符号都不是公开 API：`rpe_harness/__init__.py` 不导入或导出它，`experiments/__init__.py` 不定义公开符号。
- **禁止新增外部引用**：`tests/test_wheel_boundary.py` 以 AST 棘轮断言扫描 `src/rpe_harness`（排除 `experiments/` 自身）、`scripts/`、`examples/`、`integrations/`；现有外部引用作为基线固定，新增任何 `import rpe_harness.experiments...` 或 `from .experiments... import` 都会使测试失败。基线目前只包含：`src/rpe_harness/cli.py` 的 `benchmark` 子命令导入（`rpe_harness.experiments.basic_validation`），以及 `scripts/` 中的历史实验驱动脚本；测试文件不在棘轮范围内（测试需要直接导入实验模块）。
- **零引用脚本**：`cold_skill_test.py` 与 `stress_test.py` 没有运行时引用（只有自身模块与 `data/stress_report.json` 中的实验名字符串），但历史审计清单 `reports/audit-2026-10-13/evidence/*` 记录了它们的文件哈希；该审计清单已随 D6b-05 迁至归档分支 `archive/reports-2026-12`（见 `reports/ARCHIVE_INDEX.md`）。两个脚本仍先保留，满足“引用清理干净且有测试保障”后可在 2.7 删除。
- **2.7 / 3.0 移除**：正式移出 wheel / 删除放在 2.7（或 3.0）。Q3 已明确接受导入破坏：外部消费者若仍需实验代码，应复制对应模块或在源码 checkout 上运行旧版本。2.7 若提供导入兼容 shim，也只保留一个 minor 并在之后移除，同时在发布说明列出。

## 3. 适配器分发（Q2 / Q3）

- **优先单一发行物**：Python 侧适配器/模板优先作为 package data 随 `rpe-harness` 单一发行物分发，并通过 `importlib.resources` 读取，避免多出版本轨道；`rpe-harness hermes run` 已按 `rpe_harness.__version__` 在每次会话重新生成 Hermes `plugin.yaml`，版本与核心一致。
- **`integrations/dsh`**：明确标注为 **reference implementation**，不是 npm 包（`package.json` 保持 `"private": true`），2.6 不发 npm。使用宿主需 clone 仓库并在 checkout 中引用，或把 `integrations/dsh/` 作为 vendored 副本复制进自己的工程；vendored 副本的 `package.json` 版本跟随 `pyproject.toml`/`rpe_harness.__version__`，由版本守卫测试约束。详见 `integrations/dsh/README.md`。
- **`integrations/hermes`**：仓库内模板 `integrations/hermes/rpe-harness/plugin.yaml` 的版本跟随核心包版本，由 `tests/test_adapter_distribution.py` 守卫；`hermes_session.py` 生成的会话插件模板始终取 `__version__`，模板漂移只影响手工复制仓库模板的用户。模板兼容范围是 Hermes 1.6 原生插件 API（`register(ctx)`、`kind: standalone`、`rpe_task` 与 hooks 列表）；没有独立版本轨道，也不单独发布 PyPI 包（wheel 用户使用 `rpe-harness hermes run`）。详见 `integrations/hermes/README.md`。
- **独立包前置条件**：若未来把任一适配器拆为独立发行包（例如 DSH 发 npm 或 Hermes 插件独立 PyPI），必须先写清以下四项，未经 Q2 明确批准不得实际发布：
  1. **版本来源**：独立包版本的单一事实源（由 `pyproject.toml`/`__version__` 生成还是独立维护），以及与核心包的兼容范围如何校验。
  2. **发布流程**：触发条件、构建/测试门禁、制品校验和与 provenance/attestation（OIDC Trusted Publishing），以及未通过同提交 CI 不得发布。
  3. **与单一版本源的张力**：独立版本号会产生双版本源与锁步发布成本，必须说明如何避免核心与适配器版本漂移（或明确独立 semver 与兼容矩阵），以及回滚/追溯方式。
  4. **额外成本**：多一套供应链权限与凭证、构建/发布工作流、依赖与安全审计、测试矩阵和文档维护，以及破坏性变更时的跨包发布协调。
- **未执行项**：2.6 不实际发布 npm 或 PyPI 包（Q2：实际发布前需再次确认并配置凭证）；上述发布流程与外部宿主安装为未验证项。
