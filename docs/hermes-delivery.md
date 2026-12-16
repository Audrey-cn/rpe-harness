# 在本地 Hermes 发起一次 CSV 去重

> **[ZH] 中文文档。** 本文暂未提供英文版；完整英文入口见 [README](../README.md)。

在单用户、隔离的 Hermes CLI 或 Desktop 后端启用 `/rpe-csv`。用户明确给出列名、保留规则和新文件名，宿主提供原始 CSV。插件只登记提案，不注册模型工具，不调用规划模型，也没有确认或执行回调。

```text
/rpe-csv 按「客户编号」「地区」去重，保留首条，另存为 result.csv
```

仅按一列去重时写成 `按「客户编号」去重，保留首条，另存为 result.csv`。文件须在已授权工作区内，使用 UTF-8（可含 BOM）、逗号分隔及唯一表头。上限为 4 MiB、10 万条数据记录、含表头共 50 万个单元格，最多选 32 个不同的键列。键值不得为空。输出名由 1 至 100 个文字、数字、下划线或连字符加 `.csv` 构成，目标须为工作区下尚不存在的新文件。附加动作、保留末条、覆盖原件均无法通过此入口。

## 先在隔离环境复验

在 RPE 仓库根目录，使用已装好本项目及测试依赖的 Python。指定可信的本地 Hermes 源码和与当前 Python 兼容的 Hermes 依赖目录。若当前解释器已有 Hermes 依赖，可省略第二个变量。

```sh
RPE_TEST_HERMES_ROOT=/path/to/hermes-agent \
RPE_TEST_HERMES_SITE=/path/to/hermes-agent/.venv/lib/python3.14/site-packages \
python -B -m pytest -q -p no:cacheprovider tests/test_hermes_delivery*.py
```

[原生回归](../tests/test_hermes_delivery_native.py) 全部从命令行运行，无需 Docker、Electron、模型密钥或常驻服务。它使用独立 HOME、Hermes 配置、临时工作区和数据库，禁用 Hermes 测试进程中的 Python 网络连接和子进程启动。未指定 `RPE_TEST_HERMES_ROOT` 时两项原生测试跳过。

- 只验证 CLI 时，在上面的 pytest 命令末尾补上 `-k 'explicit_host_confirmation and cli'`。该用例给真实的 `HermesCLI._run_plugin_slash_command` 提供最小测试会话，捕获命令输出。文件和摘要来自隔离工作区，不启动交互式终端。
- 网关用例用来源为 `desktop` 的测试会话，调用 `file.attach` 上传三条合成记录。测试宿主把返回路径和内容摘要交给插件，通过真实插件发现、`command.dispatch` 和 `slash.exec` 验证拒绝与提案。还会检查更换工作目录、私聊来源与会话路由。

两项都验证追加指令和换会话被拒，之后由独立进程模拟审批，经 Host CLI 实际执行和复核，预期保留两条记录及前导零。如需在不安装 Hermes 的环境执行，请参见 [Host CLI 使用示例](host-selected-delivery.zh-CN.md)。

## 为一个任务启用插件

先确保目标 Hermes 后端的 Python 能导入本分支的 `rpe_harness`、`openpyxl` 和 `cloudpickle`，并支持 `PluginContext.register_command`。以下示例从仓库根目录为本次试用新建专用配置。只给独立后端传入这些变量，避免在日用实例或多人网关中加载。受管理的 Hermes 发行包可能忽略外部 Python 搜索路径。

```sh
trial="$(mktemp -d)"
trial="$(cd "$trial" && pwd -P)"
export HERMES_HOME="$trial/hermes"
export HERMES_RUNTIME_DIR="$trial/runtime"
export HERMES_ENABLE_PROJECT_PLUGINS=0
export RPE_HERMES_ENTRY_MODE=delivery
export RPE_HERMES_OWNER=local-reviewer
export RPE_HERMES_DB="$trial/review.db"
export RPE_HERMES_WORKSPACE="$trial/files"
mkdir -p "$HERMES_HOME/plugins" "$RPE_HERMES_WORKSPACE"
cp -R integrations/hermes/rpe-harness "$HERMES_HOME/plugins/"
printf 'plugins:\n  enabled: [rpe-harness]\n' > "$HERMES_HOME/config.yaml"
export RPE_HERMES_ATTACHMENT="$RPE_HERMES_WORKSPACE/selected.csv"
printf '客户编号,地区,姓名\n001,东,甲\n001,西,乙\n001,东,丙\n' > "$RPE_HERMES_ATTACHMENT"
export RPE_HERMES_ATTACHMENT_SHA256="$(python -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$RPE_HERMES_ATTACHMENT")"
```

在上述环境启动专用 Hermes 后端，在该会话单独发送开头的命令。使用普通 CLI 时可直接运行 `hermes`。这是 Hermes 插件的可选模式，独立于 `rpe-harness hermes run` 的模型实验入口。

- 文件由可信宿主在插件注册前指定。集成方可先调用 `file.attach`，核对宿主返回的实际工作区内路径，把该路径和所选文件的 SHA-256 一起传入。Desktop 当前的斜杠命令上下文不提供输入框的附件列表，请勿在同一条命令上挂附件。切换文件时需要用新的路径和摘要重新注册插件。
- 可用 `RPE_HERMES_SESSION_ID` 预绑定已知会话。未指定时，当前插件实例会锁定首个符合格式的本地会话，切换聊天不会带走该选择。重载实例会重置未预绑定的会话。需要核对项目目录时，可另设 `RPE_HERMES_REQUIRE_SESSION_CWD=1`。工作区内的路径约束始终生效。
- 等待网关就绪，再在有会话 ID 的本地聊天中发送命令。共享网关仅接受来源和会话路由一致的本地私聊，不接收消息平台、群聊或机器人请求。遇到 `local_hermes_session_required` 时请核对宿主传入的会话身份。转移到其他宿主时须重新选择文件并发起新提案。
- 选用受信目录时设置 `RPE_HERMES_CATALOG_ROOT` 和 `RPE_HERMES_SKILL_SNAPSHOT_ID`。缺件返回 `needs_context`，内容变化或输出已存在返回 `conflict`，合约不可用或请求超出支持范围返回 `unsupported`。这些情况需要先解决相应问题。

## 在可信终端确认并验收

收到 `awaiting_confirmation` 后先核对原始委托、原件摘要、去重列和输出路径。预览提供输入、保留及合并数量，以及部分重复记录编号。表头为第 1 条记录。以插件返回的操作 ID 查询当前内容。

```sh
rpe-harness host show "$operation_id" --owner "$RPE_HERMES_OWNER" --db "$RPE_HERMES_DB"
```

仅在使用者同意该版本的提案后，由宿主从所展示的记录取出 `digest` 和 `generation`，在模型不可操作的终端完成确认。

```sh
rpe-harness host confirm "$operation_id" --owner "$RPE_HERMES_OWNER" --db "$RPE_HERMES_DB" \
  --digest "$digest" --generation "$generation" --trusted-action
```

收到 `confirmed` 后，从本次回执取出 `confirmation_id` 并执行。过期或拒绝时停止。

```sh
rpe-harness host execute "$operation_id" --owner "$RPE_HERMES_OWNER" --db "$RPE_HERMES_DB" \
  --confirmation-id "$confirmation_id"
```

检查 `status=succeeded` 且 `delivery_verdict.passed=true`，再按 `artifact.path` 取件。可再次运行 `host show` 核对交付文件。模型或消息文本无权生成可信操作。本地同一系统用户若有权任意执行终端命令，也能操作此接口，请隔离审批端和模型的工具权限。

## 信任边界与默认关闭（2.5）

- **威胁模型**：模型起草的提案与 Hermes 插件/子进程都不可信；只有宿主与审批人可信。同 UID 的任意终端代码视为默认部署环境，本仓库不承诺同 UID 任意代码隔离；需要强隔离时，请把 Hermes 后端与审批/执行宿主放到不同 OS 用户或不同主机。
- **Hermes 沙箱**：`runs.sqlite` 及 `-wal/-shm/-journal`、`.leases` 不再位于沙箱可写根，子进程写入会失败。子进程只能写入会话目录内独立的 `spool/events.jsonl`（严格 JSONL、单行 ≤16 KiB、文件 ≤4 MiB、≤4096 行）；父进程只接受 allowlist 中的 observation/progress 事件（hook 与 `rpe_*` 观测回执），经严格 schema 校验后写入观测表。确认、审批与状态迁移只能由父进程构造，伪造的授权类事件、重放冲突、类型混淆与超限行都会被拒绝。插件 workflow 状态只落在会话目录，不再写入主账本。
- **Inbox Web 审批**：默认 fail-closed。交互终端启动时打印一次性配对码（短 TTL，最长 600 秒，带尝试上限与速率限制）；浏览器在 `POST /api/pair` 用配对码换取 HttpOnly、`SameSite=Strict` 会话 cookie 与每会话 CSRF token，之后才能访问 `/api/pending` 或提交 `/api/approve`、`/api/cancel`。未配对 GET 不返回 CSRF token 与待审批列表；配对码不进入 HTML、日志或 `/api/pending`；`POST` 强制 body 的 `owner` 与 `--owner` 过滤器一致。`--allow-headless` 不会跳过认证：无 TTY 时必须显式配合 `--allow-headless --pairing-file <0600 文件> --pairing-ttl <=600`（用户在场预置的短 TTL 配对码），否则拒绝启动。`--experimental-token-file` 的 0600 bearer token 仅为 experimental（只防其他 OS 用户，不防同 UID 代码），不计作 trusted human confirmation，响应会标记 `experimental_auth=true` 与 `trusted_human_confirmation=false`。
- **遗留 serve 写接口**：`/run`、`/events`、`/reload`、`/skills/state`、`/runs/<id>/cancel` 等写接口默认全部禁用（403）。仅显式组合 `--enable-write`（experimental）、`--workspace <目录>` 与 bearer token（TTY 输入或 0600 `--write-token-file`，仅防其他 OS 用户）才会开启，并限制写入路径在配置工作区内。该 token 不构成人工确认。
- **状态目录与账本权限**：默认状态目录收紧为 `0700`；SQLite 主库及 `-wal/-shm/-journal` sidecar 为 `0600`（不依赖 umask），租约目录 `0700`、租约文件 `0600`。
