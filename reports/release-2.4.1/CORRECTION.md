# 2.4.1 发行证据包 · append-only 更正与新校验（2026-12-16，D6b-01）

本文件是**新增更正说明**，不修改任何历史证据字节。旧报告结论、历史 JSON、旧
manifest `evidence.sha256` 均保持原样；下面的不变量可由 Git blob 与 SHA-256
复验。

## 1. 不变量与证明方式

- 基线提交：`a468b7c49af20f00b8d30c0945ff1bc669a0a1ef`（新增 2.4.1 证据包的提交）。
- 旧 manifest `evidence.sha256`：字节未变，SHA-256
  `6bb75821006614c2aa66dc846262c04b1c66fcc12904a2ffa61514c6a762d793`。
- 基线时 `reports/release-2.4.1/` 下 44 个受控文件中，43 个文件的 Git blob
  hash 与本提交一致；唯一更正的旧文件是复验脚本 `replay/replay.py`（见 §4）：
  - 基线 blob：`4205fb60728d49989fcebe6a4ecec9936653febc`
  - 旧 SHA-256（旧 manifest 记录）：`d3fa98784d93674c905a91d5d50e40e37146ea040ffe2087f4a3764dd7d0dbb2`
  - 更正后 blob：`840c02a4ee9fd9aa21383742a94d388e008ae930`
  - 更正后 SHA-256：`a334c1fb2a3d9a26ff66230dbe546b43d7ac5b4cb9dfdcb37d12acbbc2c4bd56`
- 其他历史数据文件（JSON、日志、旧 manifest、发布记录、`compat/`、`joint/`、
  `published/` 等）未改动；本目录只新增文件。
- 旧 manifest `evidence.sha256` 仍列出被 `.gitignore` 忽略的 `full.log` 与
  `full-final.log`，因此在干净检出运行 `shasum -c evidence.sha256` 会固定报这
  2 项缺失。这是历史状态，保留以便追溯；干净检出必过校验改用新的受控 manifest
  `evidence.controlled.sha256`。

## 2. 受控 manifest 与本地可选日志

- `evidence.controlled.sha256`：只列本目录中受 Git 控制的文件（含旧 manifest、
  本说明与其他新增文件，不含 manifest 自身与被忽略的本地日志）。干净检出或
  `git archive HEAD reports/release-2.4.1` 后应全部通过。
- `evidence.local-logs.json`：被忽略的本地日志单列，记录大小、预期 SHA-256 与
  本地保留说明，不进入受控 manifest：
  | 文件 | 字节数 | 预期 SHA-256 | 说明 |
  | :--- | ---: | :--- | :--- |
  | `full.log` | 6607 | `ff902a518e801ab8925e2f60de9d8d62e45c20cd2728f19cae28cdbbb54c396c` | 本机保留的忽略日志；干净检出缺失属正常，非失败 |
  | `full-final.log` | 5622 | `116b32056b6402e86dea20f8e24de0b4ad130aab96983c69e1866b43bc8e6bb6` | 本机保留的忽略日志；干净检出缺失属正常，非失败 |
- `verify_controlled.py`（新增，仅标准库）：
  - 校验受控 manifest：缺失或哈希不符即失败；输出 `OK: N controlled files verified`。
  - 检查本地日志：不存在时只打印 `optional local log missing: ...` 并继续成功；
    存在但大小/哈希不符则失败；`--require-local-logs` 可把缺失升级为失败（仅供
    本机审计）。
  - `verify_public.py`（历史文件，字节未改）仍是发布负责人核对 GitHub Release
    资产与本地重建候选的一致性脚本，不在干净检出必过项内（见 §5）。

验证命令（在 `reports/release-2.4.1/` 目录执行）：

```sh
shasum -a 256 -c evidence.controlled.sha256
python verify_controlled.py
```

## 3. 历史评分更正指向

- v1.18.0 C3 对照：新增
  [`reports/v1.18.0/c3-multimodel-comparison/correction.json`](../v1.18.0/c3-multimodel-comparison/correction.json)。
  将 4 项任务拆为 2 项正向任务与 2 项负例探针；默认降幅只报正向任务；探针中
  RPE 零模型调用/零 token。原 `results.json` 未改。主 README 中英文已改为分列
  展示并标注 historical data。
- v2.3.2 长程基准：新增
  [`reports/v2.3.2/long-horizon-benchmark/correction.json`](../v2.3.2/long-horizon-benchmark/correction.json)，
  标记 **historical scoring**（先于 `independent-seed/v2` 评分器），更正
  `wall_time_speedup_x` 的口径（7 步直出总时长 ÷ 10 步 RPE 总时长，不是七步
  加速比），并记录缺少响应模型身份/评分版本。原 JSON 未改。

## 4. 复验脚本与最小输入

原 `replay/replay.py` 模块导入时依赖同仓库被忽略的
`reports/engineering-stress-2026-12-12/`，在干净检出/归档中 `--help` 即失败
（C-60）。本次处理：

- 新增 `replay/inputs/` 保存版本化的最小输入（原样字节，协议哈希与
  `replay/results.json` 记录一致）：
  | 文件 | SHA-256 | 对应协议字段 |
  | :--- | :--- | :--- |
  | `inputs/stress.py` | `fe26d31be19de202075949f1f97bdac2cc73079804e4f39223bc57a30c51d628` | `protocol.stress.py` |
  | `inputs/faults/check.py` | `771e0e6394c52fe20db1917d4be27f9addb20251f317e4e022ac805008b8bf44` | `protocol.faults/check.py` |
  | `inputs/PLAN.md` | `7dedce20f01a24d46ff4706c4ed407b665717dfb68cc13031407296e10ccd44f` | `protocol.PLAN.md` |
  | `inputs/compare_delivery_stage.py` | `02a264af81ec5806a31b10bcddf16cd4501acbf3d9e61207dab2a2b59c148f19` | `draft_helper_sha256` |
  | `inputs/matrix.json` | `a721cbcf43f48e6ad1eab01ae997f5defb4cdd60899db98d883f5be9ef41fd2e` | 冻结矩阵 |
  | `inputs/faults/attempt-2.json` | `51f6b7e2e97fc6a02181530dd9e8407a032039ad063ea21829a0aa2c1b170ea9` | 故障注入记录 |
  | `inputs/candidate.json` | `54e1143117e3702717d90d1bfc34565f30764324d3e746059c149e300c09d8eb` | `material_commit` 来源 |
- `replay/replay.py` 仅做路径解析更正：优先使用版本化的
  `replay/inputs/`（缺失时回退旧本地路径），仓库根按脚本位置推导，并从版本化
  副本加载 `compare_delivery_stage`。协议、负载、判定条件与结果格式均未改。
- `replay/README.md` 引用的 `reports/engineering-stress-2026-12-12/` 下
  `PLAN.md`、`stress.py`、`faults/check.py` 三个最小输入也纳入版本控制（与
  `inputs/` 中副本逐字节一致），并一并保留 `PLAN.md` 所链接的
  `joint/README.md` 及其 `initial-results.json`、`results.json` 两份记录，使
  干净检出中的相关相对链接可解析。
- 干净检出/归档的自包含检查只承诺 `replay/replay.py --help` 与受控 manifest。
  完整离线复跑仍按 `replay/README.md` 准备固定 Git 对象、相邻 UAEK 仓、
  离线依赖与 2.4.1 wheel，由发布负责人执行；不因本更正而重跑或改写历史结果。

## 5. 发布负责人重建责任（`verify_public.py`）

`published/verify_public.py` 留在历史字节中，用于发布负责人从公开 GitHub
Release 重新下载资产后复核，不是干净检出测试。其输入为：拉取的 Release
JSON 元数据、下载到同一目录的 wheel/sdist/SHA256SUMS、本地重建的候选包
（`rc/`）以及从记录提交 `db60cffb6fbe48f69d8e85e884440083eb441914` 检出的
源码树（脚本中 `main/src` 与 `main/`）。责任划分：

1. 发布负责人从记录提交重建候选 wheel/sdist，并核对下载的公开资产与候选
   逐字节一致、归档成员未变，生成/核对 `published/SHA256SUMS` 与
   `published/verified.json`（新增验证结果作为新文件落盘，不改旧文件）。
2. 本仓库的干净检出只保证受控 manifest 通过、`replay.py --help` 可运行、
   本地日志缺失仅报告；`verify_public.py` 的实际执行与外部 Release 离线核验
   不在本机干净检出必过范围（需网络与候选包）。
3. 任何后续更正继续遵守 [`reports/EVIDENCE_POLICY.md`](../EVIDENCE_POLICY.md)：
   旧字节不变，新增文件带 `correction` 说明。

## 6. 前瞻登记 0/20 落盘与修复

- 新增 `reports/uaek-joint-acceptance/prospective-engineering-20/README.md`、
  `protocol.json`（原始冻结协议，取自 Git 对象
  `4b2b2f8a3eb2d9aebde1fc5c4552f2f6d053a23f`）与 `status.json`，记录正式登记
  簿 **0/20**（0 项登记、0 项完成），工程压测与模拟审批不计入自然工单。
- `reports/engineering-stress-2026-12-12/PLAN.md` 中的
  `../uaek-joint-acceptance/prospective-engineering-20/README.md` 链接现已可达，
  dangling prospective 链接已修复。
