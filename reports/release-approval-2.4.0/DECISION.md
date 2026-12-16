# RPE 2.4.0 正式发行审批单

2026-12-12 · 待项目负责人决定。当前授权止于公开草稿 PR 和跨平台 CI。正式发行范围建议限定为 RPE 的 GitHub Release。UAEK、Oria 和 PyPI 均不在本次建议范围内。

## 送审结论

**建议批准 GitHub 发行，前提是接受下列回退限制。** [PR 跨平台 CI](https://github.com/Audrey-cn/rpe-harness/actions/runs/48958339996) 在北京时间 17:33:40 至 17:35:56 首次运行全部通过。PR 保持草稿，未合并。主线仍为原基线，`v2.4.0` 标签尚未创建。GitHub 当前最新正式发行是 [v2.3.2](https://github.com/Audrey-cn/rpe-harness/releases/tag/v2.3.2)。

| 平台 | 测试结果 | DSH |
| --- | --- | --- |
| [Linux 3.11](https://github.com/Audrey-cn/rpe-harness/actions/runs/48958339996/job/150581480251) | 清单 231、核心 1,035 通过，2 项按工作流排除，Ruff 通过 | 通过 |
| [Linux 3.12](https://github.com/Audrey-cn/rpe-harness/actions/runs/48958339996/job/150581479986) | 清单 231、核心 1,035 通过，2 项按工作流排除，Ruff 通过 | 通过 |
| [macOS 3.12](https://github.com/Audrey-cn/rpe-harness/actions/runs/48958339996/job/150581480201) | 632 通过，1 项跳过 | 通过 |
| [Windows 3.12](https://github.com/Audrey-cn/rpe-harness/actions/runs/48958339996/job/150581480234) | 456 通过，11 项跳过，1 项按工作流排除，Host CLI 能力检查通过 | 通过 |

以上为工作流选测，各平台有重叠。没有把跳过和未选中的项目计为通过。[CI 记录、作业日志摘要和提交绑定](ci.json)

## 送审内容

- [草稿 PR #3](https://github.com/Audrey-cn/rpe-harness/pull/3) 以 `ba5e48ee65eed64d0e68757aecddde5586de0059` 为基线，包含一条提交，涉及 51 个文件。
- 原始本地候选 `d8d21c35d274f2fb7ce5816fdd854e7636dc376e` 使用了带本机地址的 Git 身份。保留该提交，另以同仓使用过的 GitHub 隐私邮箱生成[公开审批提交](https://github.com/Audrey-cn/rpe-harness/commit/93043305d16912a94bc21dc5a338700cbce7c697)。两份提交和 GitHub 的 PR 测试合并树都是 `05fb09a6967041e46cee1e29e311f90bdbe77e15`。PR 测试合并引用只供 CI 使用，不能作为正式发布来源。
- [复核记录](review.json)确认 32 份凭据和两份本地发行资产，独立重建的 wheel、源码包与实测候选逐字节一致。严格 Twine 和 Ruff 检查通过。原主线的技能索引等 12 个文件仍含本机目录示例，共 95 处。安装用 wheel 没有这些路径。

## 需要接受的限制

1. **退回公开版 v2.3.2 必须使用升级前快照。** [公开 wheel 核对](published-2.3.2.json)确认其 SHA-256 与回退试验中使用的旧包完全一致。候选能读取两个旧版的已完成任务。旧标签版无法核对新审批摘要，反向读取 0/3。内置来源 `e8dd019fb` 能双向读取，旧端不显示实时业务复核。切换前结清在途任务，停写备份并保留原件和产物。用独立路径恢复快照，升级后新增的任务只能从保留的新库读取。[实测与恢复记录](../engineering-stress-2026-12-12/compat/README.md)
2. **不作性能收益承诺。** 两版各 72/72 首次正确，候选各档整批中位用时较已提供正确草案的对照高 2.4%～15.3%。验证使用六份真实工程材料和模拟审批。没有证明真实人工时间、Token 或自然工单正确率改善。[验收结果](../engineering-stress-2026-12-12/README.md)
3. **发行渠道需限定。** 核验时仓库未配置名为 `PYPI_API_TOKEN` 的 Actions 仓库密钥。现有标签工作流在有令牌时也会上传 PyPI。若仅批准 GitHub，打标签前再次核对渠道，发生变化时暂停标签操作。

## 批准后才能执行

- [ ] 退出草稿并合并已通过验证的 PR。确认最终主线树与审批范围一致，核对主线 CI。如果内容变动，按变动复验。
- [ ] 用核准的主线提交创建唯一标签 `v2.4.0`，确认标签及同名发行仍空闲，保留既有资产。
- [ ] 监督正式构建和发布。工作流会重新打包，正式发布页需附[发行说明](RELEASE-NOTES.md)、最终来源完整提交及实际发布文件的 SHA-256。不得直接照抄本地摘要。保留 `rpe_harness-2.4.0-py3-none-any.whl` 和源码包。
- [ ] 下载实际资产核对来源、包内版本、完整性和回退说明，隔离安装并验证 Host 与 MCP，核实发布渠道。

上述未勾选操作均未执行。
