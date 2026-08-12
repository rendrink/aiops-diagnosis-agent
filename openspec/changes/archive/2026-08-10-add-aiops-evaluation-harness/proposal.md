## Why

当前 AIOps Agent 主要依赖单元测试和手工演示，修改 Prompt、工具参数或诊断流程后，缺少使用同一批事故判断行为是否退化的回归手段。

## 什么更改

- 增加 20 个版本化 AIOps 评测案例。
- 增加调用真实诊断 Service/Repository 的无网络 Offline Runner。
- 增加通过现有 HTTP/SSE API 运行的可选 Live Runner。
- 对计划、工具、证据、恢复状态和报告执行确定性评分。
- 对报告增加不参与硬门禁的可选 Qwen Judge。
- 输出脱敏 JSON、Markdown 和首版离线基线。

## 功能

### 新功能
- `aiops-agent-evaluation`: 可重复、可解释、区分离线回归与真实验收的 AIOps Agent 评测能力。

## 影响

- 新增后端 evaluation 包、评测 CLI、20 个案例、测试和文档。
- 不修改 Planner/Replanner，不新增前端页面，不新增外部服务。
