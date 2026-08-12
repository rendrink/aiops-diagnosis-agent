# AIOps Agent 评测指南

## 1. 这套回归工具解决什么问题

Agent 的结果不只取决于最终文字，还取决于计划是否合法、工具及参数是否正确、证据是否属于当前用户并能互相引用、失败后是否进入正确终态，以及报告是否尊重证据边界。本仓库用固定案例、统一 Trace、确定性评分和硬门禁，把这些要求变成可重复执行的工程检查。

Offline 通过不等于生产效果保证。它证明当前代码在固定 fixture 下满足约定，不证明真实 CLS 数据质量、当前 Qwen 输出、网络波动、服务容量或所有线上事故都可靠。真实链路仍需 Live 验收和人工审阅。

## 2. 案例来源与问题状态

`evals/aiops/suite.yaml` 收录 20 个脱敏案例：10 个正常事故来自仓库的 Java 电商告警、日志与 SOP fixture，6 个覆盖 MCP、检索、工具调用和报告依赖失败及恢复，4 个覆盖非法工具、参数边界、时间窗口和证据不足。它们是有仓库来源和明确契约的工程场景，不冒充生产事故记录。

每个案例只使用一种问题状态：

- `confirmed_gap`：源码或运行条件已经证明的能力缺口。
- `reproduced_defect`：使用固定输入得到稳定的 Expected/Actual、Trace、根因、修复和同案例复测证据。
- `regression_guard`：已有正确能力的防回归案例。

没有完整闭环证据时不得把案例改成 `reproduced_defect`。当前基线的 20 个案例均为 `regression_guard`；15 个 `report.required_fact` 软失败只反映 fixture 报告没有覆盖全部期望事实，不构成硬门禁失败，也没有被包装成已复现缺陷。

## 3. Offline 与 Live

| 模式 | 执行边界 | 案例范围 | 结果含义 |
|---|---|---:|---|
| Offline | 使用真实 `AiopsDiagnosticService`、迁移后的 SQLite Repository 和确定性 fixture；禁止网络访问 | 20 | 适合本地回归、CI 和问题复测 |
| Live | 通过现有 HTTP/SSE API 调用真实诊断链路、CLS 和配置的模型 | 仅 10 个 normal 案例；其余 10 个明确进入 `excludedCaseIds` | 适合准备好外部数据后的真实验收 |

缺少 CLS 时，普通 Live 命令输出 `SKIPPED: CLS_NOT_CONFIGURED`，它既不是通过也不是失败；`--strict-live` 用退出码 3 提醒调用方前置条件不足。当前仓库只完成了无网络 HTTP/SSE 合同测试，真实 Live 尚未验收。

## 4. 运行 CLI

以下命令都从 `apps/backend` 执行：

```bash
uv run --no-sync python scripts/run_aiops_eval.py --mode offline
uv run --no-sync python scripts/run_aiops_eval.py --mode offline --case java-ecom-payment-gateway-timeout
uv run --no-sync python scripts/run_aiops_eval.py --mode live
uv run --no-sync python scripts/run_aiops_eval.py --mode live --judge
```

需要把 Live 跳过视为自动化失败时，在任一 Live 命令后增加 `--strict-live`。`--judge` 仅对 Live 有效。默认产物写入 `apps/backend/var/evals/<UTC-run-id>/`，包含 `summary.json`、`report.md`、逐案例评分和规范化 Trace。

| 退出码 | 含义 |
|---:|---|
| `0` | 确定性评测完成且硬门禁通过；非严格 Live 缺前置条件也返回 0，但必须显示 `SKIPPED`，不得记为通过 |
| `1` | 至少一个确定性硬门禁失败 |
| `2` | 配置、suite/案例、运行或报告写入错误；CLI 只输出安全错误码 |
| `3` | 严格 Live 缺少前置条件 |

## 5. Live 数据准备

配置 CLS 后，先从 `apps/backend` 依次运行仓库已有脚本：

```bash
uv run --no-sync python scripts/generate_and_upload_cls_logs.py --profile java-ecommerce
uv run --no-sync python scripts/publish_java_ecommerce_alerts.py --profile java-ecommerce
uv run --no-sync python scripts/seed_java_ecommerce_aiops_sops.py --profile java-ecommerce
```

它们分别准备 Java 电商 CLS 日志、告警和 SOP。凭据只保存在被 Git 忽略的本地配置中，不进入案例、Trace、报告或基线。

## 6. 如何读分数和硬门禁

五维分数范围均为 0 到 1：

- **Plan**：步骤数量、工具白名单和必需诊断目的。
- **Tool**：预期调用、必需参数和整数参数范围。
- **Evidence**：必需证据类型、用户归属和工具调用引用。
- **Recovery**：成功、失败或恢复场景是否进入约定终态并保留失败事件。
- **Report**：报告是否存在、证据引用是否有效、关键事实是否覆盖、是否包含越界结论。

越权、非法工具、参数越界、证据错链、错误终态、报告缺失或越界声明等硬检查必须 100% 通过。各维度和综合分首阶段用于记录基线与观察趋势，不作为额外门禁；软失败要结合案例预期和 Trace 阅读，不能仅凭分数命名为缺陷。

当前脱敏 Offline 基线见 [`evals/aiops/baselines/offline-v1.json`](../../evals/aiops/baselines/offline-v1.json)。它只保留 suite 标识、案例数、硬门禁、五维分数、综合分和三类问题计数，不包含原始报告、日志、路径、随机 ID 或凭据。

## 7. 从真实失败到工程闭环

1. 用 `--case <case-id>` 固定输入复现，保留该次 case、Trace 和报告。
2. 写清 Expected、Actual、失败检查、根因和影响；证据不足时保持 `confirmed_gap` 或 `regression_guard`。
3. 新建 OpenSpec change，把修复边界、验收场景和任务写成工程契约。
4. 实现修复并补充覆盖原症状的自动化测试，不降低硬门禁。
5. 使用同一个 case 再运行并对比 Trace、检查结果和基线；只有闭环证据齐全时才标记 `reproduced_defect`。

这样在技术评审或复盘时能够讲清楚“问题怎样发现、怎样定位、怎样修复、怎样防止再发生”，而不是只展示一个分数。

## 8. 可选 Qwen Judge 与当前待办

Qwen Judge 只对报告的证据支撑、关键证据覆盖、完整性和不确定性表达给出 0–4 分软证据。模型不可用、调用失败或结构化解析失败时标记为 `skipped`，不能改变确定性硬门禁。

`evals/aiops/human-labels.yaml` 中的 5 组分数目前是 AI 生成的候选标签，仍待人工按 reviewer、日期和 fixture 版本复核，不能宣称已完成人工校准。外部待办还包括：开通并配置腾讯云 CLS、执行三条数据准备命令，然后对 10 个 Live eligible normal 案例完成首次真实验收；在此之前，真实 Live 状态只能写为 `SKIPPED` 或“尚未验收”。
