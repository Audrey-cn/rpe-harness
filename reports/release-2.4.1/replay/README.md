# 2.4.1 工程负载复验

**验收通过。** 来源提交 `1420e9d1b118bc7f2d5900a39ac8a406c3918580`，实测 wheel SHA-256 为 `a82d9ab77cae14745c3e2c0dd7d82aeb4c9fe4737f0de2f676cbbff3f31ba42e`。运行前后安装源码均与候选一致。[逐批回执和输入摘要](results.json)包含 501 次 CLI 调用和 117 个临时库的核验结果。

| 场景 | 实测结果 |
| --- | --- |
| 正常任务 | 24 批，基线 72/72，候选 72/72。六种产物的字节摘要均与原验收一致。 |
| 共享库隔离 | 错摘要未生成可执行授权，确认后换件未交付，交付后改写被实时复核识别且历史记录完好。另 15 项正常任务全部通过。 |
| 收据关联 | 161 次独立确认，160 个成功运行，含改写前已正确交付的一项。未出现串单或重复运行。 |

本轮与全量回归并行，耗时记录仅供诊断，不能推断时延或吞吐收益。

[复验程序](replay.py)复用[预定负载和判定条件](../../engineering-stress-2026-12-12/PLAN.md)、[原压力测试](../../engineering-stress-2026-12-12/stress.py)和[原故障检查](../../engineering-stress-2026-12-12/faults/check.py)。本目录只覆盖 144 次正常任务和 18 次故障批任务。每次审批由独立 CLI 调用模拟，不调用模型，不计入前瞻工单。

## 对照范围

- 基线为 RPE `e8dd019fb`，安装后逐一核对模块。两边使用同一 Python 和同版依赖，候选安装、wheel、源码中的 Python 文件必须一致。
- 输入冻结在上一轮的 Git 修订。两仓清单分别取 `e8dd019fb` 和 `863f57b23`、`b127819` 和 `95d0ab9` 的文件树。工作流、DSH 包描述等 RPE 语料取 `d8d21c35d`，UAEK 的两份 JSON 从 `b127819` 读取。DSH 包描述在此仅充当故障注入用的原始输入。所有输入均核对旧报告的 SHA-256。
- 正常批为两版各 72 次，包含独库 1、3、6 路和共享库 6 路，每档 3 轮，每轮 6 项。除独立核对业务结果及数据库，所有产物还须与上一轮同任务的字节摘要相同。
- 共享库故障批使用候选。每批分别注入 1 次错误摘要、批准后换件或交付后改写，其余 5 项须全部正常通过。同库审计检查审批、事件、运行、历史结果及当前业务复核。运行不重试。

## 离线复跑

在保留原证据的 RPE 开发区根目录执行。使用本地缓存的依赖、CPython 3.14.7 和包含上述固定 Git 对象的相邻 UAEK 仓。用 `W` 指定与 wheel 对应的 RPE 源码目录，`P` 指向 wheel 的绝对路径。结果写入新的临时目录。预检只检查基线、输入和原验收脚本摘要。

```sh
set -eu
D="$(mktemp -d)"
D="$(cd "$D" && pwd -P)"
mkdir "$D/base-src"
git archive e8dd019fb16c43fe750ee9ac23054a6cf5650bdc -- src pyproject.toml README.md LICENSE | tar -xf - -C "$D/base-src"
for arm in base rc
do
  uv venv --offline --python .venv/bin/python "$D/$arm"
  uv pip install --offline --python "$D/$arm/bin/python" cloudpickle==3.1.3 openpyxl==3.1.5 et-xmlfile==2.0.0
done
uv pip install --offline --python "$D/base/bin/python" "$D/base-src"
S=reports/release-2.4.1/replay/replay.py
.venv/bin/python -BI "$S" --preflight --base "$D/base/bin/python"
uv pip install --offline --python "$D/rc/bin/python" --no-deps "$P"
"$D/rc/bin/python" -BI "$S" --base "$D/base/bin/python" --source "$W" --wheel "$P" --out "$D/results.json"
```
