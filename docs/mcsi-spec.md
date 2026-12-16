# MCSI 接口规范 v0.1

> **[ZH] 中文文档。** 本文暂未提供英文版；完整英文入口见 [README](../README.md)。

> **研究预览（Research Preview）**：MCSI（最小因果状态接口）是路由推荐格式的研究预览，不授予执行权限，不属于 RPE-Harness 当前对外定位（本地可验证执行与审批内核）的稳定接口，字段与语义仍可能调整。当前正式执行协议见下文与 [能力目录](capability-addressing.zh-CN.md)。

## 概述

Minimal Causal State Interface（最小因果状态接口）定义了 Agent 执行链路中节点间传递的结构化状态格式。

## 核心类型

### CausalState

| 字段 | 类型 | 必需 | 说明 |
|------|------|:----:|------|
| task_type | TaskType | ✅ | 任务类型，L0 路由依据 |
| goal | str | ✅ | 当前目标，一句话描述 |
| constraints | list[str] | | 约束条件 |
| required_capability | str | | 所需能力标识 |
| input_format | str | | 输入格式 |
| priority | int | | 优先级 1-10 |
| source_ref | str | | 来源事件 ID，用于追溯 |
| session_id | str | | 会话 ID |
| created_at | float | | 创建时间戳（有限数值） |
| facts | list[str] | | 已确认事实；仍须由契约校验 |
| context_tokens_saved | int | | **已弃用（deprecated）**：自报值，不是节省量证据；仅为读取兼容保留，至少一个 minor 后移除 |

### TaskType 枚举

```
FILE_OPERATION      文件操作
CODE_GENERATION     代码生成
CODE_REVIEW         代码审查
DATA_PROCESSING     数据处理
WEB_RESEARCH        网络研究
DOCUMENT_WRITING    文档写作
SYSTEM_ADMIN        系统管理
CONVERSATION        对话
UNKNOWN             未知
```

## 使用方式

```python
from rpe_harness.mcsi import CausalState, TaskType

# 从完整事件构造最小状态
state = CausalState.from_event({
    "task_type": "data.processing",
    "goal": "清理 Excel 重复订单",
    "constraints": ["preserve_formulas"],
    "input_format": "xlsx",
    "event_id": "evt-001",
})

# 生成路由键
key = state.to_routing_key()  # "data.processing:xlsx"

# 检查是否满足协议上限（16 KiB）
assert state.within_protocol_limit()
assert state.serialized_bytes() <= 16384
```

## 设计约束

1. 单个 CausalState 的 UTF-8 JSON 序列化后 **≤ 16 KiB（16384 字节）**，与 `CausalState.serialized_bytes()` / `validate()` 及 `ContextStore` 的 16 KiB fact 上限一致；不截断约束，超限直接拒绝
2. 不包含完整历史上下文
3. 必须保留 source_ref 以便回溯
4. 下游可请求补充上下文（通过 source_ref）

### 测量口径与弃用说明（C-61 / D8-01）

- `context_tokens_saved` 是**自报**研究字段，不能作为必要状态节省 token 的证据；新代码不得写入或依赖它，旧事件/状态读取仍兼容并触发 `DeprecationWarning`，至少保留一个 minor 后移除。
- 500 字符的 `is_minimal()` 启发式不再是"最小性"度量；它已弃用并委托给 `within_protocol_limit()`（16 KiB 协议上限）。新代码使用宿主观测的 `serialized_bytes()` 或调用方实际模型可见请求字节，收益结论只来自预登记实验 A 的独立测量。

## 1.6 来源恢复

上述 CausalState 仍是路由推荐状态，不能授予执行权限。可执行能力使用独立版本化契约；必要事实由 `ContextStore` 以 `SourceRef(source,event_id,sha256)` 引用恢复，来源还绑定真实 session。正文、技能排名和分类结果不补全事实。恢复记录有 ready/needs_context/conflict/rejected 状态、字段 provenance 和 requirement_version；历史 show 不等于当前可执行，冻结计划前需 fresh revalidate。详细预算和接口见 [真实技能与维护](real-skills.md)。
