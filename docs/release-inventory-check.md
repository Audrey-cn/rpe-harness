# 可选发布清单检查

> **[ZH] 中文文档。** 本文暂未提供英文版；完整英文入口见 [README](../README.md)。

`scripts/release_inventory_check.py` 是标准库调用方，复用 UAEK 的
`release-inventory prepare/verify`，保存准备身份、每次核验结果和失败关闭的门禁状态。
默认关闭；不会自动建立Host、确认、执行或发布。

## 本地两阶段

```sh
python scripts/release_inventory_check.py prepare --enabled \
  --uaek-python /path/to/uaek-env/bin/python \
  --config /work/inventory-config.json --run /work/new-release-check \
  --release-ref <40位小写十六进制上下文标签>
```

run必须不存在，父目录真实存在。路径按调用方cwd转为绝对路径，配置内部路径仍按
配置目录解析。解释器来自显式环境；调用使用`-I -B -m src.cli`隔离cwd/PYTHONPATH，
保留venv解释器符号链接身份。关闭时不需要安装UAEK或提供这些路径。

prepare返回`awaiting_host_completion`和`gate_passed=false`，并独占保存
checkpoint.json。保存返回的`checkpoint_sha256`作为之后核验的可信摘要。
checkpoint内固定初次prepare返回的manifest SHA、原run路径、解释器及release_ref；
verify不会重新计算一个“可信manifest SHA”代替它。

按返回inventory.items里的未批准草稿，继续现有Host的当前审阅、确认、执行、
bundle/batch和completion流程。调用方保留每项operation/DB/confirmation/receipt引用。
[UAEK任务流程](https://github.com/Audrey-cn/universal-agent-embedding-kit)

```sh
python scripts/release_inventory_check.py verify --enabled \
  --run /work/new-release-check --trusted-run-sha256 <prepare返回的checkpoint摘要> \
  --batch /work/completed-batch --expected-release-ref <相同40位标签>
```

每次核验都调用public verify，生成新的`checks/<id>/check.json`与verified目录，
不会复用旧passed记录；原checkpoint字节不变。错误和被阻断的有效清单保留。
release_ref是调用方提供的上下文标签；匹配它不证明checkout或wheel的构建出处。
GitHub接线要求它等于该次`github.sha`。为以后某个目标ref检查时，重新prepare新run。

| 状态 | 退出码 | 含义 |
| --- | --- | --- |
| skipped | 0 | 默认关闭，不声称清单通过 |
| awaiting_host_completion | 0 | 已准备；仍需调用方完成Host步骤 |
| passed | 0 | 清单核验有效，且最新审查未闭环数为0 |
| blocked | 2 | 清单有效，但仍有最新未闭环项 |
| error | 1 | 输入/来源/摘要/ref/批次/工具/输出或持久化失败 |

门禁严格核对三个task ID、实际输出和摘要、非负整数计数（不接受bool），
以及total=passed+unresolved。UAEK允许未闭环清单；本发布检查的显式政策要求unresolved=0。
所有结果保持`release_approval=false`，并不代替人的发布决定。
失败不会回退为信任inventory.json，也不会读取旧Host DB来推断授权。
verify可能刷新UAEK自身ledger；不是严格零写入。

## 只读环境预检

```sh
python scripts/release_inventory_preflight.py --enabled \
  --run /work/new-release-check --trusted-run-sha256 <原checkpoint摘要> \
  --batch /work/completed-batch --expected-release-ref <相同40位标签>
```

预检默认关闭，关闭时返回skipped/0；启用后返回ready/0或error/1。
它检查原checkpoint、manifest、配置/来源快照、任务文件、completed batch的文件一致性，
以及记录的解释器能否用`-I -B`定位已安装的`src.cli`，不导入执行该CLI。
timeout默认20秒，接受大于0且不超过120秒的值。配置内相对路径按原配置目录解析。
它不打开SQLite、不调用prepare/verify/Host、不创建检查记录、锁或缓存；报告仅输出stdout。
ready只代表本机检查条件满足，始终gate_passed=false、release_approval=false；
不证明业务清单有效或GitHub runner在线。正式核验仍使用下一步verify。
预检与核验都按各自当次读取检查，不把预检结果作为可缓存的批准。

## 可选 GitHub 接线

集成开发分支的release.yml提供`workflow_dispatch`选项：inventory_check默认false，另传原run路径、
原checkpoint摘要、原completed batch路径。启用后，inventory_check job在已配置的
**self-hosted原工作区**运行，当前工具代码检出到`.inventory-gate-tool`且clean=false。
输入通过env传给固定脚本；缺参数会执行并失败，不因缺项跳过。
该job只有contents:read；原构建/发布job保留Ubuntu及原步骤。
该job先执行只读预检，再执行verify；预检失败就停止，尚未写入verify检查记录。

构建job依赖门禁：disabled/skipped继续原tag路径；success继续；failed/cancelled阻断。
两个发布步骤均明确要求success()和版本tag。原版本/tag一致性检查继续保留；
完整手动发布应选择对应版本tag，普通分支不会绕过这个检查。

prepared、batch、源配置/文件和记录解释器必须仍在原canonical路径。常规hosted runner
不能仅下载本机旧目录后继续：需要同一持久环境，不修改owned_root或回执路径。

## 不发布的手动演练与常规CI

默认分支的 `.github/workflows/inventory-rehearsal.yml` 支持从 `main` 手动运行。
在专用 runner 上导出 `RPE_INVENTORY_RUN` 和 `RPE_INVENTORY_BATCH`，分别指向该机保存的原始运行目录和已完成批次，然后启动带 `rpe-inventory-rehearsal` 标签的一次性 runner。登记时使用 `--ephemeral --no-default-labels`。
从 prepare 结果取得 checkpoint SHA-256 后执行以下命令。

```sh
gh workflow run inventory-rehearsal.yml --repo Audrey-cn/rpe-harness --ref main \
  -f inventory_run_sha256="$CHECKPOINT_SHA256"
```

预检会核对当前 GitHub 提交和原材料。GitHub 日志报告状态、摘要和计数。详细核验记录在 runner 上的 `checks/<id>/check.json`。演练只申请 contents:read 权限，按预检、verify 顺序执行。工作流没有发布步骤。常规 CI 会离线测试预检、核验、协调进程恢复和回执检查。

接线依据：[GitHub工作流语法](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
（布尔inputs、needs/always条件），[checkout接口](https://github.com/actions/checkout)
（独立path与clean选项）。

### 使用 WSL 一次性 runner 演练失败和取消

在 RPE 集成工作区运行以下命令。默认依次执行两种场景，每个场景各用一个新 runner 和一个新容器，上一场景回收完成后才开始下一场景。

```sh
python3.12 scripts/inventory_rehearsal.py --host windows-runner --payload /path/to/material.tar.gz
```

控制端需要 Python 3.11 以上、Git、`uv`、有权登记 runner 和派发工作流的 `gh` 登录，以及指向 Windows 主机的 SSH 别名。Windows 主机需运行带 Docker 的 WSL。示例中的别名为 `windows-runner`，可通过 `--distro` 指定 WSL 发行版。用 `--payload PATH` 指定此集成预先准备的材料归档。控制端核对受信任的归档摘要后，从所选 GitHub ref 提取源码并构建 wheel。

`--case preflight-failure` 只派发错误检查点摘要。`--case cancel` 使用正确摘要，等 GitHub 报告预检成功、90 秒观察步骤正在执行，再请求取消。`--case success` 可派发常规核验。传入 `--output NEW_DIR` 可以指定一个新的证据目录；默认在当前目录创建唯一目录。

每个场景的 JSON 都记录实际分配的 run、job、runner 和容器 ID。控制器在容器销毁前比较检查点、批次、Host 数据库和收据，再核对 Docker 事件和 GitHub 登记表。回收记录区分 GitHub 自动注销与协调端按身份补删。固定标签支持现有 UAEK 解析器，容器上的作业启动钩子只放行本次派发的 run ID。工作流在 checkout 前另核对 runner 名称。[工作流](../.github/workflows/inventory-rehearsal.yml) · [控制器](../scripts/inventory_rehearsal.py)

### 从协调进程断线处继续

启动单个无发布核验时，给它一个新的证据目录。协调进程意外退出后，在原协调机的 RPE 集成工作区，用新进程读取同一份回执。

```sh
python3.12 scripts/inventory_rehearsal.py --host windows-runner --payload /path/to/material.tar.gz --case success --output ./inventory-run
# 协调进程已退出，原演练容器和 runner 仍在时
python3.12 scripts/inventory_rehearsal.py --resume ./inventory-run/success.json
```

登记完成时，回执已保存实例名、runner ID、容器 ID、目标提交和材料摘要。恢复进程先与 WSL 主机及 GitHub 的实际状态核对。如果中断发生在首次派发之前，就用原 runner 和原材料派发一次。协调器调用 GitHub 前会先写入派发意图。如果这个标记已存在，重连时按实例查找原 run，核对工作流、分支、提交和运行尝试，再继续核验与回收。查询暂时为空时会等待最多 60 秒。若仍查不到，恢复命令会保留原回执和容器，可在存活窗口内用同一命令重查。有派发意图但请求从未到达 GitHub 时，自动恢复会停在这一步，避免重复提交。

证据目录由单个协调进程加锁。请保留原目录与其中的 `target.json`。恢复仍需读取原容器时，请在其 20 分钟存活窗口内重连。若容器已自动删除，而 WSL 主机已写妥回收回执，同一命令可以继续读取原回执。

### 接回正在执行的作业

`--case in-flight` 使用常规成功核验，加上默认分支工作流已有的 90 秒观察步骤。预检通过并进入观察步骤后，协调器将 run、job、runner、容器及监听进程与工作进程的 PID 和启动时钟写入 `in-flight.json` 的 `active_job`。常规 `--case success` 若在轮询中观察到正在执行的作业，也会保存这个检查点。

```sh
python3.12 scripts/inventory_rehearsal.py --host windows-runner --payload /path/to/material.tar.gz --case in-flight --checkout-cache --output ./inventory-run
# 协调进程中断后，使用原目录中的回执
python3.12 scripts/inventory_rehearsal.py --resume ./inventory-run/in-flight.json
```

恢复进程核对原作业和 Linux 进程身份，等待原 worker 完成核验，然后取证和回收。若同一个 job 已结束，可读取它的终态并完成取证。监听器已启动而 `active_job` 尚未写入的短暂窗口仍可能需要人工核对。

### 接回已写入的核验记录或回收回执

沿用上面的 `--resume` 命令。原容器刚写完唯一的 `check.json` 时，重连进程记录其 SHA-256，对照原 job 的成功记录后再回收。协调机已保存 `verified_result`、原容器已被删除时，重连会向 GitHub 核对原 run 和 job，读取 WSL 主机磁盘上原始回收回执的字节，核对摘要、容器 ID 与销毁事件。两种情况下都可以从 `recovery` 字段查看接回的原回执摘要。

### 作业成功但官方日志暂不可读

如果协调器已回收资源，回执中保存了 `cleanup_complete: true`，且错误为 `completed job log is not available yet`，请保留原目录。日志可读后，在原回执路径执行一次恢复。

```sh
python3.12 scripts/inventory_rehearsal.py --resume ./inventory-run/success.json
```

协调器核对同一个 GitHub run、job、原核验记录和回收回执，将 `status` 更新为 `passed`，并在 `log_reconciliation` 保存先前错误和补记耗时。成功后再次运行同一条命令可直接读取已完成回执。

### 两个进程同时恢复同一份回执

同一证据目录使用一把跨进程文件锁。若另一个协调进程仍在补记，后启动或未取得锁的进程会以退出码 1 返回 `another coordinator holds this evidence directory`。等持锁进程结束，在同一回执路径重试即可读取已验收的终态。只有收到这条锁占用提示时适用该重试方式。终态重试只需读取本地回执。

#### 让 UAEK 自动等锁

已有 RPE 协调器及原回执的调用方可执行以下命令。路径分别指向当前 RPE 工程中的脚本和原证据目录。

```sh
uaek release-inventory resume --rpe-script ./scripts/inventory_rehearsal.py --receipt ./inventory-run/success.json
```

UAEK 默认至多尝试 8 次，包括首次调用。锁占用时从 0.5 秒开始退避，逐次翻倍至 4 秒，可用 `--max-attempts` 和 `--retry-delay-seconds` 调整。成功返回同一终态的 `receipt_sha256`、总尝试次数和 `busy_retries`，预算用完返回 `busy_exhausted` 并退出 75。普通读取错误立即返回。

其他调用方可在 `--resume RECEIPT` 上加 `--resume-json`，读取标准输出的一份 `rpe.inventory-rehearsal-resume/v1` JSON。退出码 75 且 `status=busy` 表示锁占用。退出码 1 且 `status=error` 表示本次失败。退出码 0 时，`accepted` 表示本次完成恢复，`already_accepted` 表示读取此前完成的回执，两者都提供在锁内计算的原始文件 SHA-256。程序参数错误仍按 CLI 用法错误退出。

### 按需启用 checkout 缓存

`--checkout-cache` 适用于协调机已持有目标提交，且向 WSL 主机传送对象比该主机从远端拉取更快的情况。该开关在登记 runner 前准备当前提交的浅层 Git 对象，在容器内核对提交、文件树和对象完整性。官方 checkout 继续通过 GitHub origin 核对目标。回执 `checkout_cache` 会分别记录建包、传输和安装校验的用时。省略此开关时直接使用工作流的常规 checkout。

缓存默认关闭。启用前可比较准备、传输和远端下载耗时。工作流还会单独记录 checkout 动作包的下载。
