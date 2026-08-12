# AIOps Diagnosis Agent

> 面向 OnCall 场景的多智能体故障诊断与证据评测平台

AIOps Diagnosis Agent 用 Planner、Executor 和 Replanner 协作组织告警、日志、指标、知识库与工具调用，生成带证据引用和执行 Trace 的诊断报告，并用确定性门禁验证 Agent 是否越权、误用工具或伪造证据。

## 为什么做这个项目

OnCall 排障通常面临三个问题：信息分散在告警、日志和 SOP 中；人工分析过程难以复盘；Agent 给出的结论缺少可验证证据。本项目把“发现问题—调用工具—收集证据—形成报告—评测验收”收敛为一条可追踪链路。

```mermaid
flowchart LR
    A[告警或用户问题] --> P[Planner<br/>检索 tenant SOP 并生成计划]
    P --> E[Executor<br/>执行有边界的工具调用]
    E --> R[Replanner<br/>继续、调整或停止]
    R -->|继续| E
    R --> C[Evidence Chain + Trace]
    C --> D[Diagnosis Report]
    D --> G[Offline / Live Evaluation Gates]

    E -.-> CLS[腾讯云 CLS MCP]
    E -.-> METRIC[Prometheus / Alertmanager]
    E -.-> RAG[Knowledge RAG]
```

## 当前功能

- **AIOps 多 Agent 诊断**：基于 LangGraph 实现 `Planner -> Executor -> Replanner -> Report`，支持活跃告警入口、后台任务、SSE 进度、取消、失败状态和诊断历史。
- **证据链与 Trace**：记录计划、步骤、工具参数、工具结果摘要、日志/指标/知识证据、checkpoint 与报告引用关系。
- **真实工具边界**：通过 MCP 连接腾讯云 CLS，并支持 Prometheus、Alertmanager 与知识库工具；工具调用带超时、重试、权限和审计约束。
- **知识库与 RAG**：支持 Markdown/PDF、分块预览、持久索引、Milvus 向量检索、BM25L、RRF 融合和 Qwen rerank。
- **流式聊天 Agent**：提供 SSE 流式输出、会话记忆、Prompt、渐进式 Skill、引用详情和用户反馈。
- **用户认证与租户隔离**：聊天、知识库、MCP、诊断、证据和报告均按当前用户隔离，越权访问返回统一权限错误。
- **运行状态检查**：`/health`、`/ready`、`/config/check` 和本地请求指标用于区分存活、依赖就绪与配置问题。
- **双运行器评测**：Offline 使用固定 fixture 稳定回归；Live 通过真实 HTTP/SSE、Qwen 与 CLS MCP 验证外部链路。

## 已验证基线

以下结果来自提交 `a5c647b` 的全新克隆验证，不依赖个人配置文件：

| 门禁 | 结果 |
|---|---:|
| 后端 pytest | 238 passed |
| 前端 Vitest | 93 passed |
| OpenSpec | 43 passed |
| Offline AIOps 评测 | 20 cases，hard gate PASS |
| Offline 综合分 | 0.9625 |
| 生产依赖审计 | 0 vulnerabilities |
| tracked 文件与前端产物敏感扫描 | 0 paths |

这些数字是固定测试集上的工程基线，不代表生产 SLA，也不表示系统能自动修复或覆盖所有事故类型。Qwen Judge 是可选的报告质量评分器，不改变确定性硬门禁。

## 快速验证（无需云凭据）

建议使用 Python 3.11、uv、Node.js 24 与 npm。克隆时从 GitHub 的 **Code** 菜单复制仓库地址，并将目录命名为 `aiops-diagnosis-agent`：

```bash
git clone <从 GitHub Code 菜单复制的仓库地址> aiops-diagnosis-agent
cd aiops-diagnosis-agent
```

运行后端和 Offline 评测：

```bash
cd apps/backend
uv sync --frozen
uv run --frozen pytest
uv run --frozen python scripts/run_aiops_eval.py --mode offline
cd ../..
```

运行前端门禁：

```bash
npm ci
npm run contracts:typecheck
npm run frontend:typecheck
npm run frontend:test
npm run frontend:build
```

## 本地开发

真实聊天、Embedding、Rerank、Milvus 和 CLS MCP 需要本地配置。模板不包含真实凭据：

```bash
cp config/project.template.json config/project.json
cp config/user.project.template.json config/user.project.json
```

Windows PowerShell：

```powershell
Copy-Item config/project.template.json config/project.json
Copy-Item config/user.project.template.json config/user.project.json
```

`config/project.json` 与 `config/user.project.json` 均被 Git 忽略。前端构建阶段只读取并注入允许公开的 `frontend.apiBaseUrl`，完整模型或云配置不会进入浏览器代码。

Docker Compose **只**负责 etcd、MinIO、Milvus、Attu 和 Alertmanager：

```bash
docker compose -f infra/compose.yaml up -d etcd minio milvus attu alertmanager
```

一键启动：

```bash
./scripts/start-local.sh
```

Windows 命令提示符：

```text
scripts\start-local.bat
```

本地入口：前端 `http://127.0.0.1:5173`，后端 `http://127.0.0.1:8000`。详细安装步骤见 [Windows](docs/setup/windows.md)、[Linux](docs/setup/linux.md) 和 [macOS](docs/setup/macos.md) 指南。

## 项目结构

```text
apps/backend/           FastAPI、LangChain/LangGraph、SQLite、Alembic、评测运行器
apps/frontend/          Vue 3、Vite、TypeScript 桌面 Web
packages/api-contracts/ 前后端共享 HTTP、错误码与 SSE 契约
config/                 可提交模板与被 Git 忽略的本地 JSON 配置
evals/aiops/            Offline/Live 评测数据集与公开基线
infra/                  Milvus、Alertmanager 等本地基础设施
openspec/               可追踪的能力规格与变更记录
docs/                   安装、架构、运维和评测说明
```

## 工程化设计

仓库同时使用 `AGENTS.md`、OpenSpec、自动化测试、类型检查、依赖审计和 Offline 评测门禁约束 AI Coding。公开名称已经统一为 AIOps Diagnosis Agent；为避免无业务价值的重构，稳定的 Python 导入包 `super_ai` 保持不变。

## 安全与能力边界

- 不要在公开 Issue 中粘贴 API Key、SecretId、SecretKey、云资源 ID 或原始日志；参见 [SECURITY.md](SECURITY.md)。
- CI 不配置个人 secrets，只运行 Offline 路径，不连接 Qwen、CLS 或外部 Milvus。
- Live 模式要求使用者自行配置 Qwen、腾讯云 CLS 和相关依赖；前置条件不足时不得把跳过或失败包装成成功。
- 本项目用于辅助分析、证据整理和报告生成，不执行无人值守的生产修复。

## 许可说明

代码公开可见，但当前未授予一般性的使用、修改或再分发许可。仓库当前没有项目级 `LICENSE`，第三方组件继续遵循各自许可证；OpenSpec Skills 的独立 MIT 元数据与边界见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
