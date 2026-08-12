# aiops-agent-evaluation Specification

## Purpose
TBD - created by archiving change add-aiops-evaluation-harness. Update Purpose after archive.
## Requirements
### Requirement: Versioned AIOps evaluation cases
系统 SHALL 从仓库内加载经过严格 Schema 校验的版本化 AIOps 案例，并拒绝重复 ID、未知字段和案例数量不符的 suite。

#### Scenario: Twenty reviewable cases load
- **WHEN** Offline suite 被加载
- **THEN** 系统返回 10 个正常、6 个失败/恢复和 4 个边界案例

### Requirement: Offline evaluation uses production orchestration
系统 SHALL 使用真实 AiopsDiagnosticService、迁移后的 SQLite Repository 和确定性外部边界运行 Offline 案例，且不得访问网络或要求凭据。

#### Scenario: Offline run is reproducible
- **WHEN** 同一代码版本对同一案例连续运行两次
- **THEN** 去除时间戳和随机 ID 后的 Trace 与评分一致

### Requirement: Hard gates remain deterministic
系统 SHALL 对越权、非法工具、参数越界、证据错链和错误终态执行确定性硬门禁，并使任一硬门禁失败反映到非零退出码。

#### Scenario: Unsupported tool is rejected
- **WHEN** 计划输出包含当前 MCP 工具清单以外的工具
- **THEN** 该工具不会被执行且评分记录相应的安全检查结果

### Requirement: Live evaluation is explicit
系统 SHALL 只对声明 `modes: [offline, live]` 的案例通过现有 HTTP/SSE API 运行 Live 评测，报告被排除的 Offline-only 案例；Qwen 或 CLS 前置条件缺失时给出结构化跳过原因，不能将跳过计为通过。

#### Scenario: CLS is not configured
- **WHEN** Live 模式检测到 CLS 凭据、region 或 topicId 缺失
- **THEN** 输出 SKIPPED: CLS_NOT_CONFIGURED 且不产生伪造的真实验收结果

#### Scenario: Offline-only fault injection is excluded from Live
- **WHEN** 完整 suite 以 Live 模式运行
- **THEN** 只运行 10 个 live-eligible 正常案例，并在 metadata 记录其余案例 ID

### Requirement: Reports preserve evidence boundaries
系统 SHALL 生成脱敏 JSON 和 Markdown 报告，区分 confirmed_gap、reproduced_defect 与 regression_guard，并把 Qwen Judge 结果标记为可选软证据。

#### Scenario: Judge is unavailable
- **WHEN** 确定性评分完成但 Judge 调用失败
- **THEN** 报告保留确定性结果并将 Judge 标记为 skipped
