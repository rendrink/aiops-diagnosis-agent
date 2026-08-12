## 1. 建立 OpenSpec 工程契约

- [x] 1.1 创建 `add-aiops-evaluation-harness` 的元数据、Proposal、Design、Tasks 和 `aiops-agent-evaluation` delta spec，明确范围、真实性边界、风险和退出码。

## 2. 定义案例、Trace 和评分数据模型

- [x] 2.1 创建 evaluation 公共入口、严格 Pydantic 模型、YAML suite 加载器及共享测试工厂，拒绝未知字段、重复 ID 和数量不符的 suite。

## 3. 实现确定性评分和分级门禁

- [x] 3.1 实现 Plan、Tool、Evidence、Recovery、Report 五维评分、权重重新归一化、案例聚合和确定性硬门禁，并以专注测试覆盖非法工具、证据错链和终态错误。

## 4. 使用真实诊断 Service 实现 Offline Runner

- [x] 4.1 使用真实 `AiopsDiagnosticService`、迁移后的 SQLite Repository 和确定性边界实现无网络 Offline Runner、统一 Trace、案例隔离与规范化重复性比较。

## 5. 建立 20 个真实来源案例

- [x] 5.1 创建 `aiops-offline-v1` suite、10 个正常案例、6 个失败/恢复案例和 4 个边界案例，并验证来源、Schema、模式资格和 10/6/4 分布。

## 6. 生成稳定报告并提供 Offline CLI

- [x] 6.1 实现脱敏且稳定的 JSON/Markdown 报告、Offline CLI、运行产物目录和退出码 `0`/`1`/`2`，复用现有敏感字段规则并覆盖报告与 CLI 测试。

## 7. 增加可选 Live Runner 和 Qwen Judge

- [x] 7.1 通过现有 HTTP/SSE API 实现案例资格过滤、Live 前置检查与真实链路 Trace，增加严格退出码 `3`、结构化跳过原因和不参与硬门禁的可选 Qwen Judge。

## 8. 形成真实基线、文档和最终交付

- [x] 8.1 连续运行并比较完整 Offline suite，人工审阅真实性分类，提交脱敏 `offline-v1` 基线和使用文档，通过完整质量门后同步并归档 OpenSpec capability。
