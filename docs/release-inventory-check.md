# 已退役的联合发布清单检查

> **[ZH] 中文文档。** 本文暂未提供英文版；完整英文入口见 [README](../README.md)。

旧版 UAEK 清单检查、双仓交接实验和配套自托管演练已退役。发布流程不再提供旧参数，如仍收到旧请求则阻止构建。历史回执仅用于离线核对，不能替代当前提交的验证或发布授权。常规发布条件见 [release-process.md](release-process.md)。

## 保留的核验方法

- 冻结输入、目标提交和预期摘要，独立核对中间产物、最终内容和操作顺序。相同行数也可能对应错误的客户或顺序。交接后重新确认，不沿用上一操作的批准。
- 中断恢复时，先核对原有运行身份与副作用。记录暂缺时保留未知状态和原回执，不自动重发。核验结果、资源回收和发布授权分开判断。
- [延迟取证](../tests/test_inventory_rehearsal_delayed_sources.py) 和 [终态回执](../tests/test_inventory_rehearsal_saved_evidence.py) 仅离线重放保留的样本。业务顺序的反例见 [交接测试](../tests/test_task_handoff_acceptance.py)。
