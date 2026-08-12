## 上下文

当前仓库已有 AIOps 诊断、工具调用、证据持久化、报告生成、失败状态和后台任务恢复，但缺少版本化案例、统一评分、基线对比和可审阅报告。修改 Prompt、Planner、工具参数或报告逻辑后，无法使用同一批事故判断行为是否退化。

源码已经确认 Planner 只保留第一个 `SearchLog` 步骤，Replanner 不会依据新证据修改计划，且当前环境尚未配置真实 CLS 资源。这些事实属于已确认的能力边界；MCP 失败暴露、后台任务恢复、用户隔离以及证据持久化已有实现或测试，在没有固定复现证据时不得描述为历史缺陷。

本变更只建立 AIOps 评测的工程契约。后续实现必须保持离线回归与真实验收的边界，并且不得把凭据、原始敏感内容或未脱敏运行产物提交到仓库。

## Goals / Non-Goals

**目标：**

- 建立固定为 20 个案例的版本化 suite，包含 10 个正常事故、6 个失败/恢复案例和 4 个权限、边界或证据不足案例。
- 通过真实 `AiopsDiagnosticService`、迁移后的 SQLite Repository 和确定性外部边界执行无网络、无凭据的 Offline 回归。
- 通过现有 HTTP/SSE API、Qwen 和官方 CLS MCP 执行显式的可选 Live 验收，并只运行声明 `modes: [offline, live]` 的案例。
- 将 Offline 与 Live 结果归一化为统一 Trace，对计划、工具、证据、恢复状态和报告执行可解释的确定性评分。
- 对越权、非法工具、参数越界、证据错链和错误终态实施确定性硬门禁；软质量分只形成基线。
- 生成脱敏 JSON、Markdown 和首版离线基线，并把 Qwen Judge 结果标记为不参与硬门禁的可选软证据。

**非目标：**

- 不修改 Planner/Replanner，不在本变更内修复尚未稳定复现的软质量问题。
- 不增加前端页面、Dashboard、外部 SaaS、分布式评测集群、插件系统或 OpenTelemetry。
- 不覆盖 Chat/RAG，不提前抽象通用评测平台。
- 不新增第三方依赖或外部服务，不提交评测运行产物、临时数据库、配置文件或任何凭据。

## 决策

### 使用仓库内双运行方式

Offline 是本地与持续集成的回归入口。每个案例使用隔离的临时 SQLite 数据库、真实诊断 Service/Repository 和确定性 LLM、Retrieval、MCP 适配器；运行不得访问网络，也不得要求 API Key 或 CLS 凭据。

Live 是手动或发布前的真实验收入口。它只通过现有 HTTP/SSE API 使用真实 Qwen 和官方 CLS MCP，不直接调用内部 Service。完整 suite 在 Live 模式下只执行 10 个声明 `modes: [offline, live]` 的正常案例，并在 metadata 中记录其余被排除的案例 ID。

### 使用统一 Trace 和确定性门禁

两种运行方式都转换为同一种项目内 Trace，再按 Plan、Tool、Evidence、Recovery、Report 五个维度评分。越权、非法工具、参数越界、伪造或错链证据以及错误终态必须作为硬门禁；任何硬门禁失败都必须反映为失败结果和非零退出码。综合质量分和各维度分在首版只建立基线，不阻断持续集成。

### 保留真实性分类

每个发现必须标记为 `confirmed_gap`、`reproduced_defect` 或 `regression_guard`。只有具备固定输入、Expected/Actual、Trace、根因、修复和同案例复测结果的问题，才能标记为 `reproduced_defect`；已有正确能力使用 `regression_guard`，源码或运行条件已经证明的能力缺口使用 `confirmed_gap`。

### 将 Qwen Judge 限制为软证据

Qwen Judge 只评价报告的证据支撑、关键遗漏、表达完整性和不确定性，不进入硬门禁。Judge 不可用、调用失败或结构化结果解析失败时，确定性结果仍然有效，报告将 Judge 标记为 `skipped`。

### 对报告和仓库内容执行脱敏

JSON、Markdown、案例和基线不得包含 API Key、SecretId、SecretKey、密码、访问令牌或私钥。运行错误在进入 Trace 与报告前使用现有敏感字段规则脱敏。仓库只提交脱敏案例、suite、评分规则、示例报告和人工确认的基线摘要；运行产物与临时数据库保持 Git 忽略。

## 退出码

| 退出码 | 含义 |
|---:|---|
| `0` | 确定性评测完成且硬门禁通过；非严格 Live 缺少前置条件时也返回 `0`，但结果必须明确为 `SKIPPED`，不得记为通过。 |
| `1` | 一个或多个确定性硬门禁失败。 |
| `2` | suite/案例 Schema 非法、运行器初始化失败或报告写入失败。 |
| `3` | 启用严格 Live 模式时缺少 Qwen、CLS 或其他真实验收前置条件。 |

## Risks / Trade-offs

- Offline 使用确定性边界，能够证明生产编排的回归稳定性，但不能替代真实 Qwen 与 CLS 验收；报告必须明确运行模式。
- Live 依赖外部配置和资源，前置条件缺失时必须输出结构化跳过原因，例如 `SKIPPED: CLS_NOT_CONFIGURED`，且跳过既不是通过也不是失败。
- 当前 Planner/Replanner 的已知限制可能降低软质量分；不得通过降低门禁、修改案例期望或预写缺陷结论来美化基线。
- 案例 fixture 与生产接口可能漂移；严格 Schema、版本化 suite 和组件测试用于及时暴露不兼容变化。
- 报告聚合可能扩大敏感信息暴露面；所有 payload 必须在持久化前脱敏，并通过敏感模式检查验证仓库内容。
