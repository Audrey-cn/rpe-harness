# 用原文与已选文件创建提案

<p><a href="host-selected-delivery.md"><strong>English</strong></a> | <strong>简体中文</strong></p>

> **定位**：RPE-Harness 是本地可验证执行与审批内核，能力面是固定契约的确定性数据清洗/变换（CSV/JSON/env/SQLite），不是泛编程或任意文件操作平台。本页覆盖其中的 JSON 排版与 CSV 去重指令。

本分支的 Host CLI 和 Python 接口均可直接使用下列三种完整指令。宿主在用户选择文件时记录路径和 SHA-256。RPE 读取原文生成提案，向审批人展示预览。确认和执行仍然分开。整条路径可在本地 CLI 运行，无需 Hermes、Docker 或模型密钥。

| 原文示例 | 文件要求 | 交付验收 |
| --- | --- | --- |
| `按「客户编号」「地区」去重，保留首条，另存为 out.csv` | 工作区内已选 CSV，单键时写一列 | 独立复算保留行，逐字段检查行序、前导零与原件 |
| `Minify input.json into out.json.` | 选中的工作区根目录文件必须是 input.json | 只改空白，保留数值字面量、字符串转义及字段顺序 |
| `Pretty-print input.json into out.json.` | 同上 | 同样保留原始词元，检查两空格缩进和结尾换行 |

文件名主体使用 1 至 100 个文字、数字、下划线或连字符，目标必须是工作区内的新文件。JSON 输入须为严格 UTF-8 JSON，最大 1 MiB，重复字段被拒绝。CSV 要求详见[文件限制](hermes-delivery.md)。附加动作、模糊指令、文件或摘要不符时停止，不能凭失败结果接着执行。

## 试用 CLI

先将候选版本安装到独立 Python 环境，从该环境启动终端。下面只使用临时文件。首条命令中的 `mktemp` 会创建新目录，后续命令在同一终端中运行。

```sh
work="$(mktemp -d)"
work="$(cd "$work" && pwd -P)"
printf '%s\n' '{ "code": "0041", "price": 1.00e+2 }' > "$work/input.json"
selected_sha="$(python -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$work/input.json")"
rpe-harness host start --db "$work/host.sqlite" --workspace "$work" \
  --owner local --session-id demo --attachment input.json --attachment-sha256 "$selected_sha" \
  --text 'Minify input.json into out.json.' > "$work/proposal.json"
python -m json.tool "$work/proposal.json"
```

请核对 `status=awaiting_confirmation`、`source.raw`、`proposal.input_sha256`、`draft.execution` 和 `delivery_preview`。此时没有输出文件。将提案留在模型不可写的位置，直接用已展示的操作 ID、版本和摘要发起确认。下列示例模拟本地可信审批端，仅在使用者同意后单独运行。

```sh
operation="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["operation_id"])' "$work/proposal.json")"
digest="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["digest"])' "$work/proposal.json")"
generation="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["generation"])' "$work/proposal.json")"
rpe-harness host confirm "$operation" --owner local --db "$work/host.sqlite" \
  --generation "$generation" --digest "$digest" --trusted-action > "$work/approval.json"
python -m json.tool "$work/approval.json"
```

确认收到 `confirmed` 后再执行。若原件已变或确认过期，重新选择文件并复核新提案。

```sh
confirmation="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["confirmation_id"])' "$work/approval.json")"
rpe-harness host execute "$operation" --owner local --db "$work/host.sqlite" \
  --confirmation-id "$confirmation"
rpe-harness host show "$operation" --owner local --db "$work/host.sqlite"
```

交付须同时满足 `status=succeeded` 和 `delivery_verdict.passed=true`。本例文件内容应为 `{"code":"0041","price":1.00e+2}` 并带末尾换行。以后再运行 `host show` 会复核当前文件。若内容发生变化，业务验收会失败，历史运行记录仍会保留。

## 嵌入已有宿主

```python
op = api.start_task(
    raw_user_request,
    {"owner": owner, "session_id": session_id, "workspace": str(workspace)},
    selected_input={"path": selected_filename, "sha256": digest_at_selection},
)
```

`selected_input` 只由宿主提供，不能混用模型草案、`--request` 或 `--from-operation`。不传选择信息的既有接口继续走普通起草流程，原文与草案冲突时仍会阻断。用户提供的文本不能充当批准。接入模型时，必须将可信审批端与模型可执行的终端隔离。

旧版可以读出普通运行状态，但不提供新版本的实时业务复核。版本回退前结清待确认任务，交付时使用支持 `delivery_verdict` 的版本。
