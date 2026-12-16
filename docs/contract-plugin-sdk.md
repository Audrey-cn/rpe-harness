# 契约插件 SDK 作者指南（`rpe.contract/v1`）

本指南面向为 RPE-Harness 编写第三方确定性合约插件的开发者。SDK 协议标识为
`rpe.contract/v1`，实现在 [`src/rpe_harness/contract_sdk.py`](../src/rpe_harness/contract_sdk.py)，
公开测试夹具在 [`src/rpe_harness/contract_testing.py`](../src/rpe_harness/contract_testing.py)，
可安装示例包在 [`examples/contract-plugin-package/`](../examples/contract-plugin-package/README.md)。

## 1. 范围与信任模型

- 插件是**宿主已安装的可信代码**（Python entry point 包），不是模型输出，也不由 SDK 施加沙箱。模型或调用方只能提供草稿/请求参数、输入与输出路径和原文引用；RPE 负责路径校验、冻结计划、审批、暂存、独立 Oracle 验收与原子发布。
- 插件不能绕过审批或降低验收标准：`validate_options` 只做参数准入；`verify` 必须独立重算期望结果；只有 `verify` 返回的 `passed is True` 才允许发布。
- 非目标：插件市场、运行时动态下载、把 `evolution`/`assets` 接入 SDK、新增内置业务能力（2.6 冻结，Q8）。
- 运行条件：Python `>=3.11`；插件包可声明依赖 `rpe-harness>=2.4,<3`。

## 2. 最小可安装示例包

示例包 [`examples/contract-plugin-package/`](../examples/contract-plugin-package/README.md)
演示完整路径：`pyproject.toml` entry point、带 `option_schema` 的 `example.uppercase`
合约、`FakeContractHost` 通过用例与被独立 Oracle 拒绝的用例。

```bash
# 在与 rpe-harness 相同的 Python 环境（核心尚未上 PyPI 时用 --no-deps）
pip install --no-deps ./examples/contract-plugin-package
rpe-harness host capabilities --db /tmp/example-runs.sqlite
```

`pyproject.toml` 中的 entry point 声明（组名固定为 `rpe_harness.contracts`）：

```toml
[project.entry-points."rpe_harness.contracts"]
example-uppercase = "rpe_contract_example.plugin:PLUGIN"
```

核心回调示意（与示例包 `src/rpe_contract_example/plugin.py` 一致）：

```python
from rpe_harness.contract_sdk import (
    ContractPlugin, MissingContractOption, PluginExecutionPlan, UnsupportedContractOption,
)

CASES = ('upper', 'lower')
OPTION_SCHEMA = {
    'required': ['case'],
    'properties': {'case': {'type': 'string', 'enum': list(CASES)}},
}

def validate_options(options, raw):
    unknown = set(options) - {'case'}
    if unknown:
        raise ValueError(f'unsupported example.uppercase options: {sorted(unknown)}')
    if 'case' not in options:
        raise MissingContractOption('case')
    if options['case'] not in CASES:
        raise UnsupportedContractOption(f'case must be one of {list(CASES)}')
    raw.decode('utf-8')  # invalid UTF-8 raises ValueError
    return {'case': options['case']}

def execute(plan, raw):
    text = raw.decode('utf-8')
    output = (text.upper() if plan.options['case'] == 'upper' else text.lower()).encode('utf-8')
    return output, {'transformed_characters': len(text)}

def verify(plan, raw, staged):
    expected = (raw.decode('utf-8').upper() if plan.options['case'] == 'upper'
                else raw.decode('utf-8').lower()).encode('utf-8')
    matches = staged == expected
    return {'passed': matches, 'checks': {'matches_independent_case_oracle': matches}}

PLUGIN = ContractPlugin(
    capability='example.uppercase',
    executor_id='example/uppercase',
    input_formats=('txt',),
    validate_options=validate_options,
    execute=execute,
    verify=verify,
    option_schema=OPTION_SCHEMA,
    description='Transform UTF-8 text case with an independent oracle over the original bytes',
)
```

## 3. `ContractPlugin` 字段参考

`ContractPlugin` 是 frozen dataclass，构造时完成校验。

必需字段：

| 字段 | 规则 |
| :--- | :--- |
| `capability` | 小写点分标识符，正则 `[a-z][a-z0-9_.-]{2,63}`；不能是保留内置能力 `tabular.deduplicate`、`json.normalize`、`xlsx.inspect`；同一注册表中不能重复注册（`replace=True` 可替换）。 |
| `executor_id` | 非空字符串，写入计划与审计证据。 |
| `input_formats` | 非空扩展名元组（不含点，小写；`.env`/`.env.*`/`*.env` 推断为 `env`）。 |
| `validate_options(options, raw)` | 准入校验并返回规范化选项 `dict`，见第 5 节。 |
| `execute(plan, raw)` | 返回 `(bytes, metrics)`，见第 6 节。 |
| `verify(plan, raw_input, staged_bytes)` | 独立 Oracle，返回含 `passed` 的 `dict`，见第 6 节。 |

可选字段：

| 字段 | 默认值与说明 |
| :--- | :--- |
| `output_formats` | `None`：输出扩展名必须与输入格式相同；设为元组（如 `('csv',)`）可跨格式输出。 |
| `contract_version` | 正整数，默认 `1`；写入计划、确认合同和目录 `entry_id = <capability>/v<contract_version>`。升级规则见第 10 节。 |
| `constraints` | `frozenset({'preserve_original', 'preserve_order'})`；请求只能使用其子集。 |
| `description` | 进入 capabilities 的自描述文本。 |
| `executor_revision` / `verifier_revision` | 默认取回调函数源码（`inspect.getsource`）的 SHA-256；源码不可得时退化为 `module.qualname` 字符串的 SHA-256。可在生成的/不可检视的回调上显式提供 64 位小写 SHA-256。修订号进入目录快照与执行选择证据，代码变化会要求重新审阅。 |
| `option_keys` | 选项名的唯一标识符元组（`[A-Za-z_][A-Za-z0-9_]{0,63}`）。用于 capabilities 元数据、执行字段和显式 review-context 事实。 |
| `option_schema` | 可选 JSON Schema 片段 `{"properties": {<name>: <schema>, ...}, "required": [...]}`，`required` 必须是 `properties` 的子集；属性名不得为 `input_path`/`output_path`，必须是严格 JSON。声明后选项类型会导出到 `contract_schemas` 与 MCP。若未显式给 `option_keys`，按 `properties` 顺序自动推导；两者同时给出时集合必须一致。 |

内置插件合约 `tabular.filter`、`json.patch`、`env.patch`、`sqlite.query_export` 由同一 SDK 定义，可作为参考实现。

## 4. 草稿五字段与 `requirements`/`quote`/`fields` 覆盖规则

模型提交的草稿（`rpe.proposal/v1` 的 `draft`）必须**恰好**包含五个顶层键：

`capability`、`constraints`、`execution`、`requirements`、`unresolved`。缺少或多出键会返回 `needs_context` 与 `missing: ["draft_fields"]`。

- `capability`：已注册能力名。
- `constraints`：字符串列表，必须是插件 `constraints` 的子集；计划中会排序去重。
- `execution`：必须含 `input_path`、`output_path`，以及插件声明的选项（键名与 `validate_options` 接受的一致）。草稿中的相对路径相对宿主 workspace 解析，且必须位于 workspace 内；最终路径要求输入是已存在普通文件、输出是新建路径、禁止 `..`/NUL/符号链接、输入输出不得相同。输入格式由扩展名推断，输出扩展名必须符合 `output_formats`。
- `unresolved`：非空字符串列表；必须为 `[]` 才能进入 `awaiting_confirmation`，否则返回 `needs_context`（`missing: ["unresolved"]`）并逐条给出 `unresolved clause: ...`。
- `requirements`：1–32 条映射行。每行是一个对象，键只能是 `text`、`quote`、`quote_ref`、`fields`、`source_ref`：
  - `text`（必填）：非空字符串，描述要求。
  - `fields`（必填）：非空、无重复的指针列表，指针只能是 `/capability`、`/constraints` 和 `/execution/<key>`（`<key>` 为 `draft.execution` 中实际存在的键）。**不能**映射 `/requirements` 或 `/unresolved`。
  - `quote` / `quote_ref`：每行必须至少含其一。`quote` 为非空字面字符串时必须是原始请求原文（或 `quote_ref`/`source_ref` 指向来源）的**字面子串**，否则该行报 `requirements.<i>.quote` 缺失；`quote: null`（且无 `quote_ref`/`source_ref`）表示 `proposed_default`，不要求原文命中。`quote_ref` 通过 RPE 的引用地址解析并得到引文与字符范围。
  - `source_ref`：显式上下文来源引用，此时 `quote` 必须是该来源文本中的字面引文，且所映射字段须与来源的显式 facts 一致；上下文引用不能授权 `/capability`。
  - **覆盖规则**：指针集合为 `{'/capability', '/constraints'} ∪ {'/execution/' + k | k ∈ draft.execution}`；所有 `requirements[].fields` 的并集必须覆盖该集合的每一个指针，缺失指针会出现在 `missing` 中。`/capability` 与 `/constraints` 即使未在 `execution` 中出现也必须覆盖。

可审阅草稿示例（示例包能力；覆盖了全部五个草稿字段与四个执行指针）：

```python
raw = ("Please uppercase the whole file notes.txt into notes.upper.txt with case=upper "
       "and keep the original file unchanged.")
draft = {
    "capability": "example.uppercase",
    "constraints": ["preserve_original"],
    "execution": {"input_path": "notes.txt", "output_path": "notes.upper.txt", "case": "upper"},
    "requirements": [
        {"text": "Uppercase the whole file with case=upper",
         "quote": "uppercase the whole file", "fields": ["/capability", "/execution/case"]},
        {"text": "Read notes.txt and write notes.upper.txt",
         "quote": "notes.txt into notes.upper.txt",
         "fields": ["/execution/input_path", "/execution/output_path"]},
        {"text": "Keep the original file unchanged",
         "quote": "keep the original file unchanged", "fields": ["/constraints", "/execution/input_path"]},
    ],
    "unresolved": [],
}
```

请求/计划层面的 `schema_version=2` 是 `ContractRegistry.plan_from_request` 的精确请求格式（字段少一个或多一个都会以 `plugin contract requires an exact schema_version=2 request` 拒绝），不是草稿的字段。SDK 输入上限为 `MAX_PLUGIN_INPUT_BYTES = 4 MiB`；`validate_options`、`execute` 与 `verify` 看到的 `options` 都是经 `validate_options` 规范化后、以规范 JSON（`options_json`）持久化的字典，进入计划摘要。

## 5. `validate_options` 错误约定

签名：`validate_options(options: dict, raw: bytes) -> dict`

- 调用时机：准入（`plan_from_request`）阶段，路径已校验、输入字节已按 4 MiB 上限读取且尚未冻结计划。`options` 是 `execution` 中除 `input_path`/`output_path` 之外的全部键（JSON 解码后的值，可能包含列表/对象）；`raw` 是精确的输入字节。
- 返回值：**必须是 `dict`**（否则 `ValueError: plugin validate_options must return a dict`），且必须可序列化为严格 JSON（无 `NaN`/`Infinity`）。返回值作为规范化选项写入计划，后续 `plan.options`、`execute`、`verify` 与确认合同看到的是规范化后的值。请拒绝未知键、补齐默认值、校验类型与范围。
- 错误约定（均为 `ValueError` 及其子类）：
  - `raise ValueError(...)`：参数/输入非法，提案或运行以 `rejected` 结束，消息进入 `errors`。
  - `raise MissingContractOption(field)`（位于 `rpe_harness.contract_sdk`，子类 `ValueError`）：缺少某个必需选项。提案流程映射为 `needs_context`，`missing` 含 `execution.<field>`；`field` 可通过异常属性 `.field` 取得。
  - `raise UnsupportedContractOption(...)`（子类 `ValueError`）：请求本身可解析但功能超出合约支持范围，提案流程映射为 `unsupported`。
  - 非 `ValueError` 的意外异常（如 `KeyError`）可能被上游归为 `rejected` 或 `failed`；请显式转换为上述错误。
- 约束：纯函数、确定性、不写文件/不发布输出/不依赖外部状态；同一输入与选项必须得到相同规范化结果，因为它决定 `plan.sha256` 与审阅中展示的合同。SDK 不强制校验 `option_keys` 与 `validate_options` 接受的键一致；请让二者与 `option_schema` 保持一致。

## 6. `execute` 与 `verify` 返回约定

`plan` 是冻结的 `PluginExecutionPlan`：`capability`、`contract_version`、`executor_id`、`executor_revision`、`verifier_revision`、`input_path`、`output_path`、`input_format`、`output_format`、`input_sha256`、`options_json`、`constraints`、`goal`、`source_ref`、`session_id`；提供 `.options`（解析后的选项字典）、`.sha256`（计划摘要）与 `.to_dict()`/`.from_dict()`。路径为绝对路径；输出目标尚未存在。

`execute(plan, raw) -> (bytes, metrics)`：

- SDK 先重新读取输入并核对 `input_sha256`（变化则报 `input changed after plan creation`），再调用 `execute`；`raw` 即计划绑定的字节。
- 必须返回二元组 `(bytes, metrics)`：第一项必须是精确的 `bytes`（`bytearray`/`str` 会被拒绝为 `plugin execute must return (bytes, metrics)`）；第二项为映射或 `None`，进入 `prepared['metrics']`（当前仅作为暂存元数据记录，不写入最终 artifact；artifact 的指标来自 `verify` 返回值，见下）。
- 不要直接写 `plan.output_path`：执行结果只写入 SDK 管理的暂存文件，验收通过后才由 RPE 原子硬链接发布，且禁止覆盖已有输出。
- 执行必须确定性、与外部状态无关（相同输入字节 + 选项 → 相同输出字节）。异常会使运行失败/拒绝且不发布。

`verify(plan, raw_input, staged_bytes) -> dict`：

- SDK 重新读取原始输入并核对 `plan.input_sha256`，再读取暂存字节作为 `staged_bytes` 调用 `verify`；`verify` 应只依赖 `plan.options`/`plan.constraints`、原始输入字节与暂存字节，**不要**调用 `execute` 或信任生产者提供的元数据，应独立重算期望输出（共享解析器时可在返回值的 `verification_basis` 中如实披露，参考内置 `tabular.filter`）。
- 必须返回 `dict`。**只有 `verdict.get('passed') is True`（字面布尔 `True`）才算通过**；`1`、`"true"`、`None` 等一律视为未通过（`passed=False`）。建议同时返回 `checks: {...}` 说明各检查项；其余键会保留在 `verification` 结果中。
- SDK 会在返回值上覆盖/补充：`passed`、`plan_sha256`、`input_sha256`、`output_sha256`、`input_bytes`、`output_bytes`。若希望 artifact 带上 `input_rows`/`output_rows`/`removed_rows`，请在 `verify` 返回值中包含这三个键；或包含 `root_type` 以带上 `root_type`。
- `passed is True` 时 RPE 才标记该暂存产物已验证并允许发布；`passed` 非 `True`、返回非字典或抛出异常都会使运行失败（`independent artifact verification failed`），不产生输出文件，暂存文件被清理。
- 插件在宿主进程中加载后，由 `proposal.py` 使用 `cloudpickle` 序列化（上限 16 MiB）传给执行 worker；请保持回调为可导入的模块级函数/可序列化对象，避免依赖仅存在于父进程的不可序列化状态。

## 7. Entry point 发现与 `plugin_load_errors`

- Entry point 组名：`rpe_harness.contracts`（常量 `contract_sdk.ENTRY_POINT_GROUP`）。
- Entry point 目标可以是 `ContractPlugin` 实例，也可以是返回 `ContractPlugin` 的无参可调用对象。
- 发现时机：每个 `ContractRegistry` 首次 `get`/`has`/`list_plugins`/`describe`/`plan_from_request` 或 capabilities 构建时懒加载一次；进程级默认注册表为 `contract_sdk.DEFAULT_REGISTRY`（运行时的 `HostAPI`、`HarnessRuntime`、MCP 均使用它）。测试可创建独立的 `ContractRegistry`。
- 加载失败不会中断其他插件或内置能力：`ep.load()`/调用/类型检查/保留名注册的异常记录为 `registry.load_errors` 条目 `{"entry_point": <name>, "error": "<ExceptionType>: <message>"}`，并出现在：
  - `HostAPI.capabilities()["plugin_load_errors"]`
  - `rpe-harness host capabilities` 的 JSON `plugin_load_errors`
  - MCP `rpe_capabilities` 的 `structuredContent.plugin_load_errors`
- 若 entry point 返回的能力名已在注册表中（例如已运行时注册），该 entry point 被静默跳过；声明保留内置能力名会触发 `ValueError` 并记入 `plugin_load_errors`。重复调用 `load_entry_points()` 对同一注册表不再重新加载。
- 运行时显式注册：`DEFAULT_REGISTRY.register(plugin, replace=False)` 与 `DEFAULT_REGISTRY.unregister(capability)`。

## 8. 假宿主测试（`FakeContractHost`）

公开模块 `rpe_harness.contract_testing` 提供 `FakeContractHost`：它在临时目录中复用真实的 `ContractRegistry` 准入、`register_staging_bytes` 暂存、`verify` Oracle 校验与 `publish_output` 原子发布（仅在 `passed is True` 时发布），不需要 SQLite、审批回调或 worker 进程；暂存文件总会被清理。

```python
from rpe_harness.contract_testing import FakeContractHost
from rpe_contract_example.plugin import PLUGIN

def test_plugin_pass_and_reject(tmp_path):
    host = FakeContractHost(tmp_path, PLUGIN)
    ok = host.run("example.uppercase", b"Hello\n", options={"case": "upper"})
    assert ok.passed is True and ok.published is True
    assert ok.output_path.read_bytes() == b"HELLO\n"
    assert ok.verification["checks"]["matches_independent_case_oracle"] is True
    assert ok.metrics == {"transformed_characters": 6}
```

`FakeContractHost(root, *plugins)` 和 `host.run(capability, raw, *, options=None, constraints=(), input_name=None, output_name=None)` 的约定：

- 准入失败（未知能力、未知/缺失选项、非法路径、不支持的约束、非字典返回值等）抛出对应的 `ValueError` 子类，与真实宿主的 `rejected`/`needs_context`/`unsupported` 映射一致。
- 返回 `FakeHostResult(plan, passed, published, output_path, staged_bytes, metrics, verification)`。Oracle 拒绝时 `passed=False, published=False`，`output_path` 不存在，`staged_bytes` 仍可检查；通过时按 `output_name`（默认 `output.<output_format>`）发布输出。
- 集成测试仍应覆盖完整审批路径：`HostAPI.start_task → confirm → execute` 或 `HarnessRuntime.run`；示例包的隔离安装测试（`tests/test_contract_plugin_package.py`）还在干净 venv 中验证了 entry point 发现、capabilities/MCP 可见、`plugin_load_errors` 与真实执行。

## 9. capabilities / MCP 元数据与 `schema_pending`

`HostAPI.capabilities()`（及 `rpe-harness host capabilities`、MCP `rpe_capabilities`）会列出已注册插件：

- `contracts` / `contract_metadata[<capability>]`：`capability`、`entry_id`（`<capability>/v<contract_version>`）、`contract_version`、`description`、`input_formats`、`required_execution`、`execution_fields`、`option_keys`、`constraints`、`platform_requirements`、`schema_status`。
- `contract_schemas[<capability>]`：可导出时的 JSON Schema（`additionalProperties: false`；`required` 与 `required_execution` 相同；`properties` 含 `input_path`、`output_path` 与选项）；否则为 `null` 且 `schema_status == "schema_pending"`。
- `contract_readiness[<capability>]`：`{"status": "ready"}` 当且仅当能力可执行且 schema 可导出；schema 缺失时为 `{"status": "schema_pending", "reason": "schema_unavailable"}`，不计入 `ready`。
- MCP `rpe_start_task` 的 `draft.oneOf` 与 `capability.enum` 只包含 schema 可导出的能力；`schema_pending` 能力不会出现在 MCP 草稿分支中，且 `CapabilityCatalog.resolve` 对其返回 `unsupported` / `reason: schema_pending`，因此在声明 schema 之前无法通过提案流程进入 `awaiting_confirmation`。

Schema 导出规则：

1. 声明了 `option_schema`：导出完整 schema，`properties` 合并 `input_path`/`output_path` 与 `option_schema.properties`，`required` 为 `["input_path", "output_path", *option_schema.required]`，`additionalProperties: false`。
2. 未声明 `option_keys` 且未声明 `option_schema`（无选项插件）：导出宽松 schema，仅要求 `input_path`/`output_path`，`additionalProperties: true`；能力可为 `ready`。
3. 声明了非空 `option_keys` 但未声明 `option_schema`：`schema_pending`（SDK 无法推断选项类型）；请补 `option_schema` 或把选项声明收敛为空并只靠 `validate_options` 校验（后者不会在 schema/元数据中描述选项，也不接受对应选项的 review-context facts）。

`plugin_load_errors` 始终是列表（无错误时为空），每个元素形如 `{"entry_point": "...", "error": "..."}`。

## 10. `rpe.contract/v1` 兼容与 `contract_version` 升级规则

- `rpe.contract/v1` 指插件协议：`ContractPlugin` 字段与回调签名、`PluginExecutionPlan` 结构、entry point 组 `rpe_harness.contracts`、`plan_from_request` 的 `schema_version=2` 请求格式、以及 `verify` 的 `passed is True` 语义。RPE 2.x 保持 v1 向后兼容（仅做可选字段等增量扩展）；任何不兼容的签名/语义变更将以新的协议版本（如 `rpe.contract/v2`）和迁移文档发布，不会静默破坏 v1 插件。
- `contract_version`（正整数）是**单个合约**的语义版本，写入计划、确认合同与目录 `entry_id`。请求中省略时默认取注册插件的 `contract_version`；显式传入且不等于插件版本时拒绝：`contract_version does not match registered plugin`。
- 必须升级 `contract_version` 的情形：会改变相同输入与选项下输出字节/格式/编码/约束语义、选项默认值或规范化结果、验收规则，或使旧确认计划不再适用的行为变更。升级后旧 `contract_version` 的待确认提案/确认在再次规划或执行时失败，需要基于新版本重新审阅。
- 不需要升级 `contract_version` 的情形：仅 `description` 文案或文档变化。注意默认的 `executor_revision`/`verifier_revision` 取自函数源码哈希，任何源码改动（包括重构）都会改变修订号并使进行中的执行选择失效、要求重新审阅；这是 fail-closed 的保守行为。对无法检视源码的可调用对象可显式提供稳定修订号，但只有在你自行保证语义未变时才应这样做。
- 同一注册表按 `capability` 唯一索引，不能同时注册同一能力的多个 `contract_version`；若需并行运行两个版本，请使用不同的能力名分别发布。`verify` 与 `execute` 始终收到同一个冻结 `plan`，其中的 `contract_version` 与选项是审阅过的版本。
- 已知限制：2.6 不提供插件指令式 schema 自动生成（选项 schema 必须显式声明 `option_schema`）；不提供插件市场或动态下载；插件加载失败可通过 `plugin_load_errors` 诊断但不会阻塞其他能力。发行边界与 `experiments` 弃用时间表见 [docs/release-boundaries.md](release-boundaries.md)。
