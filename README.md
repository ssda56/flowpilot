<div align="center">

# FlowPilot v3.1

**用自然语言处理请假、会议和差旅的 AI 办公工作台**

[![CI](https://github.com/ssda56/flowpilot/actions/workflows/ci.yml/badge.svg)](https://github.com/ssda56/flowpilot/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-1.3-1C3C3C?logo=langchain&logoColor=white)](https://langchain-ai.github.io/langgraph/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20Server-6B4FBB)](https://modelcontextprotocol.io/)
[![MySQL 8.4](https://img.shields.io/badge/MySQL-8.4-4479A1?logo=mysql&logoColor=white)](https://www.mysql.com/)
[![Redis](https://img.shields.io/badge/Redis-8.12-DC382D?logo=redis&logoColor=white)](https://redis.io/)
[![Qdrant](https://img.shields.io/badge/Qdrant-1.21-243B55)](https://qdrant.tech/)
[![React 18 + Ant Design 5](https://img.shields.io/badge/React%2018-Ant%20Design%205-1677FF?logo=react&logoColor=white)](https://ant.design/)

*用自然语言办理年假审批、多人会议协调与差旅规划——先给出有据可查的方案，再由有权限的人逐项确认执行。*

[项目复盘](docs/PORTFOLIO.md) · [回归记录](evals/reports/regression.md) · [逐例评测](docs/evaluation.html) · [界面预览](#界面预览) · [核心亮点](#核心工程亮点一览) · [系统架构](#系统架构) · [量化实验](#三大实测实验与求职证据直达) · [90s 演示](docs/DEMO_SCRIPT_90S.md) · [快速启动](#快速开始)

</div>

## 从一次请假看系统如何工作

员工申请三天年假，同时要求改期冲突会议。FlowPilot 检查余额、工作日和日历，把请假与改会拆成两张确认卡。只确认请假时，会议保留原时段，主管收到审批单。模型负责提出候选操作，后端校验权限、版本和幂等键。

[查看两张确认卡](docs/assets/05-independent-actions.png) · [刷新后恢复会议选时](docs/assets/06-interrupt-restored.png) · [查看工作流代码](backend/app/workflows/oa_graph.py)

> 本轮使用 Mock 模型与出行回放。真实模型凭据尚未配置。下方的功能回归、任务评测与检索消融分别统计。

---

## 界面预览

> 以下均为本仓库前端（React 18 + TypeScript + Ant Design 5）与后端联调的真实运行截图，顶栏始终透明标注当前运行模式（`Mock / Replay / Live`）。

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/01-login.png" alt="登录与演示账号切换" />
      <p align="center"><b>1. 认证与快捷角色切换</b><br/><sub>HttpOnly Cookie + CSRF 防护、前端零硬编码密码、实时系统健康与数据模式徽章</sub></p>
    </td>
    <td width="50%">
      <img src="docs/assets/02-assistant.png" alt="办公助手与实时进度" />
      <p align="center"><b>2. 办公助手与 SSE 实时进度</b><br/><sub>自然语言入口、快捷场景、手动表单兜底与独立逐项确认卡流转</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/assets/03-calendar.png" alt="日历周视图与共同空档" />
      <p align="center"><b>3. 日历周视图与多人忙闲交集</b><br/><sub>确定性 15 分钟步长空档计算（避开午休/假期/差旅）、他人日历匿名忙闲隐私保护</sub></p>
    </td>
    <td width="50%">
      <img src="docs/assets/04-traces.png" alt="执行记录与双 Agent MCP 调用明细" />
      <p align="center"><b>4. 执行记录与双 Agent / MCP 调用树</b><br/><sub><code>office</code> / <code>travel</code> 委派链路、固定路由、预算消耗、MCP 耗时与节点事件流</sub></p>
    </td>
  </tr>
</table>

---

## 核心工程亮点一览

| 工程维度 | 解决的真实痛点 | 关键指标与验证结果 |
|---|---|---|
| **1. 可追溯混合 RAG + 反思补搜** | 制度问答幻觉、条款过期、多条件漏召回 | `BAAI/bge-small-zh-v1.5`(512 维) + Qdrant 与 jieba BM25 经 RRF 融合回查 MySQL 原文；30 例消融测试越权/过期违规 **`0`**，Recall@3 **`97.53%–100%`** |
| **2. 受约束双 Agent + 独立 MCP** | 自由 ReAct 失控、越权调工具、工具难复用 | LangGraph 固定路由白名单 + 硬预算（Office≤2 / Travel≤5 / MCP≤8 / 60s）；独立 stdio `Travel MCP` 热调用 P50 **`1.59 ms`**、Redis 命中 **`0.19 ms`**，非差旅误派 **`0`** |
| **3. 强一致事务与幂等确认** | 重试重复扣额度、并发死锁、模型绕权写库 | 严格 6 级主键升序 InnoDB 行锁、`runs.active_slot` 生成列单线程约束、10 并发同键幂等 & 异内容 `409` 全通过，事务内零外部 I/O |
| **4. 完整测试与工程化闭环** | AI Demo 难验证、难复现、无降级兜底 | **T01–T45 完整验收矩阵** + [51 项后端与 12 项浏览器测试](evals/reports/regression.md)+ Redis/Qdrant/Langfuse 故障显式降级 + GitHub Actions CI |

---

## 系统架构

```mermaid
flowchart LR
    UI[React 18 + Ant Design 5 工作台] --> API[FastAPI 鉴权 / CSRF / SSE]
    API --> G[LangGraph 固定路由工作流]
    G --> O[Office Agent]
    G --> T[Travel Agent]
    O --> L[LangChain 7 个只读工具]
    L --> B[业务查询与制度 RAG]
    B --> SQL[(MySQL 8.4 业务库)]
    B --> K[Qdrant + jieba BM25 + RRF]
    T --> C[MCP Client 重连网关]
    C --> S[Travel MCP Server / stdio]
    S --> X[高德地图 & OpenWeather / Replay]
    C --> R[(Redis 缓存 & 原子限流)]
    O --> M[Model Gateway / DeepSeek · Qwen · Mock]
    T --> M
    M --> R
    API --> E[单项确认与行锁事务引擎]
    E --> SQL
    G -. 脱敏异步导出 .-> F[Langfuse]
    G --> CP[(MySQL 8.4 检查点库)]
```

### 关键架构设计：两种人工交互严格分离

| 交互类型 | 触发场景 | 实现机制 | 副作用与边界 |
|---|---|---|---|
| **信息补充中断** | 缺字段、地点消歧、选择候选会议时段 | LangGraph `interrupt()` + `AIOMySQLSaver` 检查点持久化，经 `POST /api/runs/{id}/resume`（`run_resumes` 去重）恢复 | 恢复节点**禁止写业务库**，仅校验输入并沿原线程继续推理 |
| **业务写入确认** | 提交/撤回申请、两级审批、创建/改期/取消会议 | 服务端持久化 `pending_actions` 快照（10 分钟有效期），图保存动作 ID 后即结束；用户逐卡调用 `POST /api/actions/{id}/resolve` | 携带 `Idempotency-Key` + `X-CSRF-Token` 走严格行锁事务，**不恢复图、不调模型**；手填表单共用同一路径 |

> **隔离原则**：Redis、Qdrant、Langfuse 与大模型均**不参与**审批写入事务；业务余额、日历占用、审批状态与幂等回执全部以 MySQL 8.4 事务为唯一事实来源。

---

## 三大实测实验与求职证据直达

[![离线对照评测，点击查看两条结果不同的用例](docs/assets/07-evaluation.png)](docs/assets/07-evaluation.png)

下载 [独立 HTML 报告](docs/evaluation.html) 后用浏览器打开，可按输入、用例编号或通过情况筛选。详见[判分规则与失败复盘](docs/PORTFOLIO.md#哪些结果值得追问)。

| 维度 | 报告 / 文档入口 | 核心实测结论（严格区分离线基线与真实联调） |
|---|---|---|
| **实验一 · 单 / 双 Agent 对照** | [报告](evals/reports/exp1_agent_mode_report.md) | 同一组 36 条样本，严格通过数由 26 提升至 28。差异集中在两条上海差旅场景，两种模式可用的工具路径不同。 |
| **实验二 · Travel MCP 工程验证** | [exp2_mcp_report.md](evals/reports/exp2_mcp_report.md) | 进程内直调 vs stdio 冷/热调用（`1.59 ms`）vs Redis 命中（`0.19 ms`）；独立 CLI 零 OA DB 复用、断连重连（`generation` 递增）与 Schema 漂移拒绝全通过 |
| **实验三 · 混合 RAG 四组消融** | [exp3_rag_ablation_report.md](evals/reports/exp3_rag_ablation_report.md) | 30 例制度问答 BM25 / Qdrant(512 维) / RRF / RRF+反思补搜 4 组对照，权限与有效期违规 **`0`**，Recall@3 `97.53%–100%` |
| **T01–T45 完整验收矩阵** | [docs/ACCEPTANCE_MATRIX.md](docs/ACCEPTANCE_MATRIX.md) | 45 条业务、并发、10 并发幂等、检查点恢复、安全与降级约束逐条映射到可执行测试函数 |
| **90 秒面试演示分镜** | [docs/DEMO_SCRIPT_90S.md](docs/DEMO_SCRIPT_90S.md) | 完整 0–90 秒面试录屏/现场演示脚本、5 个演示账号职责与启动命令 |

---

## 里程碑交付状态

| 里程碑 | 核心内容 | 状态 |
|---|---|---|
| **M0 数据与鉴权** | MySQL 8.4 全量迁移（`runs.active_slot` / `CHECK`）、`AIOMySQLSaver` 恢复、Seed 数据、Cookie/CSRF/RBAC、分项 `/api/health` | 已完成 |
| **M1 领域与事务引擎** | 多角色 `hr_scopes`、`ConflictService`、纯计算函数、6 级行锁事务与幂等回执、§2.7 审批阻塞/退出、OA REST API | 已完成 |
| **M2 MCP / Redis / RAG** | `travel_mcp` stdio 服务与独立 CLI、Redis 缓存与原子限流降级、Qdrant + BM25 + RRF + 反思补搜、实验二/三报告 | 已完成 |
| **M3 双 Agent & LangGraph** | Model Gateway 与硬预算、7 个 LangChain 只读工具、双 Agent 固定路由与 `interrupt()` 恢复、SSE、Langfuse 脱敏导出 | 已完成 |
| **M4 前端工作台** | React 18 + Ant Design 5 重构版工作台（5 大核心页面 + 代码分割）、Playwright 业务流程及故障注入测试 | 已完成 |
| **M5 评测与作品集收口** | 实验一 36 例对照评测、T01–T45 验收矩阵与补齐测试、GitHub Actions CI、90 秒演示脚本 | 已完成（真实外部密钥联调按需开启） |

---

<details>
<summary><b>展开查看：完整技术栈与仓库结构</b></summary>

### 技术栈总览

| 层次 | 选型 | 用途 |
|---|---|---|
| 前端工作台 | React 18、TypeScript、Vite 6、Ant Design 5 | 办公助手、我的申请、日历周视图、审批与待办、执行记录 |
| 后端服务 | Python 3.12、FastAPI、Pydantic v2、HTTPX、SSE | 异步 API、契约校验、实时进度流与断线恢复 |
| Agent 与编排 | LangChain、LangGraph、`AIOMySQLSaver` | 7 个只读工具安全封装、固定路由、并行分支与中断恢复 |
| 大模型接入 | Model Gateway（DeepSeek / Qwen / Mock） | 预算计数、1 次格式修复、认证失败不静默切 Mock |
| 外部工具协议 | MCP Python SDK（stdio）、高德 API、OpenWeather | 独立 `travel_mcp` 服务包 + 独立 `tools/travel_cli` 客户端 |
| 混合检索 | `BAAI/bge-small-zh-v1.5`、Qdrant、jieba、BM25、RRF | 双路召回、MySQL 原文核验、1 次反思补搜与原子版本发布 |
| 数据与缓存 | MySQL 8.4、SQLAlchemy 2、`aiomysql`、Alembic、Redis | 行锁事务、检查点独立库、外部结果缓存与原子限流降级 |
| 追踪与质量 | Langfuse、pytest、Playwright、Ruff、GitHub Actions | 脱敏异步导出、T01–T45 验收与离线 CI 门禁 |

### 仓库目录

```text
flowpilot/
  AGENTS.md                  # 架构红线、开发规范与里程碑约定
  compose.yaml               # Docker Compose 交付编排（Web / API / MySQL / Redis / Qdrant）
  .github/workflows/ci.yml   # 无密钥离线 CI（Ruff + Pytest + Vite Build）
  backend/
    app/                     # api, agents, workflows, domain, prompts, services, integrations, retrieval, infrastructure, db
    migrations/              # Alembic 迁移（含 MySQL 8.4 active_slot 生成列与 CHECK 约束）
    scripts/                 # seed_data.py, policy_index.py（索引构建/发布/回滚）
  travel_mcp/                # 独立 Travel MCP Server 包（stdio + replay / live 适配器）
  tools/travel_cli/          # 独立 MCP CLI 客户端（零 OA 数据库依赖）
  fixtures/                  # 模拟账号、制度文本、2027 工作日历与出行回放数据
  web/                       # React 18 + TypeScript + Ant Design 5 工作台
  tests/                     # unit / contract / concurrency / recovery / e2e（T01–T45）
  evals/                     # 实验一（单/双 Agent）、实验二（MCP）、实验三（RAG 消融）脚本与报告
  docs/                      # ENV_SETUP.md, ACCEPTANCE_MATRIX.md, DEMO_SCRIPT_90S.md, assets/
  scripts/                   # check_env.py 及本地便携服务启停脚本
```

</details>

---

## 快速开始

```powershell
# 1. 复制环境变量模板（Mock 与 Replay 无需外部模型密钥，数据库等服务仍需配置）
if (-not (Test-Path .env)) { Copy-Item .env.example .env }

# 2. 启动本地 Redis (6379) & Qdrant (6333) 并执行 5 项环境自检（或使用 docker compose up）
.\scripts\start-local-services.ps1
uv run python scripts/check_env.py

# 3. 数据库迁移、导入模拟数据并发布制度双路索引
uv run alembic -c backend/alembic.ini upgrade head
uv run python -m backend.scripts.seed_data
uv run python -m backend.scripts.policy_index publish

# 4. 启动后端 (http://127.0.0.1:8000) 与前端 (http://127.0.0.1:5173)
uv run uvicorn backend.app.main:app --reload --port 8000
cd web && npm install && npm run dev
```

[运行完整回归、复现三组实验与配置真实模型](docs/VALIDATION.md)

更多环境配置与踩坑记录见 [docs/ENV_SETUP.md](docs/ENV_SETUP.md)，架构约束与开发规范见 [AGENTS.md](AGENTS.md)。
