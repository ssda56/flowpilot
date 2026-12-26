<div align="center">

# FlowPilot v3.1

**面向可控生产的智能办公 OA 工作台（AI 应用工程作品集）**

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-1.3-1C3C3C?logo=langchain&logoColor=white)](https://langchain-ai.github.io/langgraph/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20Server-6B4FBB)](https://modelcontextprotocol.io/)
[![MySQL 8.4](https://img.shields.io/badge/MySQL-8.4-4479A1?logo=mysql&logoColor=white)](https://www.mysql.com/)
[![Redis](https://img.shields.io/badge/Redis-Cache%20%26%20RateLimit-DC382D?logo=redis&logoColor=white)](https://redis.io/)
[![Qdrant](https://img.shields.io/badge/Qdrant-Hybrid%20RAG-243B55)](https://qdrant.tech/)
[![React 18 + Ant Design](https://img.shields.io/badge/React%2018-Ant%20Design%205-1677FF?logo=react&logoColor=white)](https://ant.design/)

*用自然语言办理年假审批、多人会议协调与差旅规划——先给出有据可查的方案，再由有权限的人逐项确认执行。*

</div>

---

## 核心工程主线

FlowPilot 围绕一次完整的**“查差旅制度 → 核对市内行程与日程冲突 → 逐项确认提交申请”**，重点验证 AI 应用落地中最容易失控的三件事：

| 核心能力 | 解决的问题 | 工程实现 |
|---|---|---|
| **1. 可追溯 RAG + 反思补搜** | 制度问答幻觉、条款过期、多条件漏召回 | `BAAI/bge-small-zh-v1.5` + Qdrant 语义召回与 jieba BM25 关键词召回经 RRF 融合，回查 MySQL 原文核验可见性与有效期；证据不足时定向改写补搜 1 次，强制限额仍由规则表校验 |
| **2. 受约束双 Agent + 独立 Travel MCP** | 自由 ReAct 死循环、越权调工具、工具难复用 | `Office Agent` + `Travel Agent` 运行在 LangGraph 固定路由白名单与严格预算内；外部地理/路线/天气封装为独立 stdio `Travel MCP Server`（高德 + OpenWeather + 固定回放），供 Web API 与独立 CLI 复用 |
| **3. 强一致事务与幂等确认** | 重试重复扣额度、并发冲突、模型绕过权限写库 | 严格分离“补问中断（`interrupt()`）”与“业务写入确认（`pending_actions` 快照 + `Idempotency-Key`）”；事务内严禁任何外部 I/O，按固定主键顺序加 InnoDB 行锁，MySQL 8.4 生成列唯一索引约束每线程单活跃运行 |

---

## 系统架构

```mermaid
flowchart LR
    UI[React + Ant Design 工作台] --> API[FastAPI 鉴权 / CSRF / SSE]
    API --> G[LangGraph 固定路由工作流]
    G --> O[Office Agent]
    G --> T[Travel Agent]
    O --> L[LangChain 只读工具]
    L --> B[业务查询与制度 RAG]
    B --> SQL[(MySQL 8.4 业务库)]
    B --> K[Qdrant + BM25 + RRF]
    T --> C[MCP Client 网关]
    C --> S[Travel MCP Server / stdio]
    S --> X[高德地图 & OpenWeather / Replay]
    C --> R[(Redis 缓存 & 限流)]
    O --> M[Model Gateway / DeepSeek · Qwen · Mock]
    T --> M
    M --> R
    API --> E[单项确认与行锁事务服务]
    E --> SQL
    G -. 脱敏异步导出 .-> F[Langfuse]
    G --> CP[(MySQL 8.4 检查点库)]
```

> **设计隔离原则**：Redis、Qdrant、Langfuse 与模型层均**不参与**审批写入事务；业务余额、日历占用、审批状态与幂等回执全部以 MySQL 8.4 事务为唯一事实来源。

---

## 三个端到端业务场景

1. **请年假并协调冲突会议**（`leave_with_meetings`）
   - 并行核查年假余额/工作日历、本人冲突会议与适用制度；分别生成年假提交、改期自有会议、向他人发起改期请求三张独立确认卡。支持局部失败重算而不重复预占额度。
2. **差旅规划、预算核算与到会约束**（`trip`）
   - 本地冲突/制度查询与 `Travel Agent`（经 Travel MCP 查地点消歧、市内路线时长与天气）并行汇合；服务端使用 `Decimal(12,2)` 复算费用与补贴，到站时间变化时自动撤销过期结论并标红迟到风险。
3. **多人忙闲交集与会议创建**（`meeting`）
   - 聚合已排会议、已批年假与差旅硬占用（不暴露他人隐私详情），排除午休后求共同空档；确认写入时事务内二次复查，防止并发撞期。

---

## 技术栈

| 层次 | 选型 | 用途 |
|---|---|---|
| 前端工作台 | React 18、TypeScript、Vite 6、Ant Design 5 | 对话与确认卡、我的申请、会议周视图、审批待办、执行详情 |
| 后端服务 | Python 3.12、FastAPI、Pydantic v2、HTTPX、SSE | 异步 API、契约校验、进度流与断线快照恢复 |
| Agent 与编排 | LangChain、LangGraph、`AIOMySQLSaver` | 统一只读工具封装、固定路由、并行分支与中断恢复 |
| 大模型接入 | Model Gateway（DeepSeek / Qwen / Mock） | 预算计数、结构化输出校验与离线可复现测试 |
| 外部工具协议 | MCP Python SDK（stdio）、高德 API、OpenWeather | 独立 `travel_mcp` 服务包 + 独立 `tools/travel_cli` 客户端 |
| 混合检索 | `BAAI/bge-small-zh-v1.5`、Qdrant、jieba、BM25、RRF | 双路召回、MySQL 原文回查、反思补搜与原子版本发布 |
| 数据与缓存 | MySQL 8.4、SQLAlchemy 2、`aiomysql`、Alembic、Redis | 业务事务与行锁、检查点独立库、外部结果缓存与限流降级 |
| 追踪与质量 | Langfuse、pytest、Playwright、Ruff、Docker Compose | 脱敏调用树、T01–T45 验收矩阵与三类量化对照实验 |

---

## 仓库结构

```text
flowpilot/
  AGENTS.md                  # 架构红线、开发规范与里程碑约定
  compose.yaml               # Docker Compose 交付编排（Web / API / MySQL / Redis / Qdrant）
  pyproject.toml / uv.lock   # Python 3.12 依赖锁定与 Ruff / Pytest 配置
  backend/
    app/                     # api, agents, workflows, domain, prompts, services, integrations, retrieval, infrastructure, db
    migrations/              # Alembic 数据库迁移（含 MySQL 8.4 active_slot 生成列与 CHECK 约束）
    scripts/                 # 制度索引构建/发布/回滚、模拟数据初始化
  travel_mcp/                # 独立 Travel MCP Server 包（stdio + replay / live 适配器）
  tools/travel_cli/          # 独立 MCP CLI 客户端（零 OA 数据库依赖）
  fixtures/                  # 模拟账号、制度文本、工作日历与出行回放数据
  web/                       # React + TypeScript + Ant Design 五大工作台
  tests/                     # unit / contract / concurrency / recovery / e2e（覆盖 T01–T45）
  evals/                     # 实验一（单/双 Agent）、实验二（MCP）、实验三（RAG 消融）
  docs/                      # ENV_SETUP.md 及契约/演示文档
  scripts/                   # check_env.py 及本地便携服务启停脚本
```

---

## 开发进度与评测计划

| 里程碑 | 内容 | 状态 |
|---|---|---|
| **Env & Skeleton** | 云 MySQL 8.4 四库隔离、`uv` 依赖锁定、`AIOMySQLSaver` 探针、本地 Redis/Qdrant、`bge-small-zh-v1.5` 离线缓存、前后端与 MCP 骨架 | 已完成（`ruff` / `pytest` / `vite build` / 5 项环境自检全通过） |
| **M0 数据与鉴权** | 全量表迁移（含 `runs.active_slot` / `CHECK` 约束）、`AIOMySQLSaver` 重启恢复、Seed 模拟数据、Session/Cookie/CSRF/RBAC、分项 `/api/health` | 已完成（`ruff` + 12 项 M0 集成/约束/恢复测试全通过） |
| **M1 领域与事务引擎** | 多角色与管辖迁移、`ConflictService`、纯计算模块、严格行锁顺序事务引擎、§2.7 阻塞与退出、业务 REST API | 已完成（`ruff` + 22 项单元/契约/并发测试全通过） |
| **M2 MCP / Redis / RAG** | `travel_mcp` stdio 服务与独立 CLI、MCP 重连网关、Redis 缓存与原子限流降级、Qdrant + BM25 + RRF + 反思补搜、实验二（[报告](evals/reports/exp2_mcp_report.md)）& 实验三（[报告](evals/reports/exp3_rag_ablation_report.md)） | 已完成（`ruff` + 32 项全量测试通过） |
| **M3 双 Agent & LangGraph** | Model Gateway 与硬预算控制、7 个 LangChain 只读工具、Office/Travel 双 Agent（`delegated`/`single`）、固定工作流与 `interrupt()` 恢复、SSE、Langfuse 脱敏导出 | 已完成（`ruff` + 39 项全量测试通过） |
| **M4 前端工作台** | React 18 + Ant Design 5 认证壳、五大企业级工作台页面、SSE 进度与逐项确认卡、Playwright 三大场景端到端测试 | 已完成（`vite build` + `ruff` + 3 项 Playwright E2E + 39 项后端全通过） |
| **M5 全量回归与评测** | 实验一 36 例单/双 Agent 对照（[报告](evals/reports/exp1_agent_mode_report.md)）、T01–T45 完整映射与补齐测试（[矩阵](docs/ACCEPTANCE_MATRIX.md)）、GitHub Actions CI（[配置](.github/workflows/ci.yml)）、90 秒演示脚本（[分镜](docs/DEMO_SCRIPT_90S.md)） | 已完成（46 项自动化测试 + 3 项 E2E + 三大离线实验报告全齐备；真实外部密钥联调按需开启） |

### 作品集实测证据直达

| 维度 | 报告 / 证据入口 | 核心亮点 |
|---|---|---|
| **实验一 · 单/双 Agent 收益** | [evals/reports/exp1_agent_mode_report.md](evals/reports/exp1_agent_mode_report.md) | 36 条标注用例 × 2 模式 = 72 次离线基线对照，非差旅误派 = `0`，含真实失败/降级案例复盘（明确标注真实模型待联调） |
| **实验二 · Travel MCP 工程验证** | [evals/reports/exp2_mcp_report.md](evals/reports/exp2_mcp_report.md) | stdio 热调用 P50 `4.03 ms`、Redis 命中 `0.89 ms`，零 OA DB 独立 CLI 复用、断连重连与 Schema 漂移拒绝全通过 |
| **实验三 · 混合 RAG 四组消融** | [evals/reports/exp3_rag_ablation_report.md](evals/reports/exp3_rag_ablation_report.md) | 30 例制度问答 BM25 / Qdrant(512 维) / RRF / RRF+反思补搜对照，越权/过期违规 `0` |
| **T01–T45 验收矩阵** | [docs/ACCEPTANCE_MATRIX.md](docs/ACCEPTANCE_MATRIX.md) | 45 条业务、并发、幂等、恢复与安全约束逐条映射到可执行测试函数 |
| **90 秒面试演示分镜** | [docs/DEMO_SCRIPT_90S.md](docs/DEMO_SCRIPT_90S.md) | 演示账号、启动命令与 0–90 秒完整演示路径 |

> 本仓库严格区分**已验证实现**、**固定回放模式**与**规划中模块**，所有公开文档与配置均已脱敏，不含任何真实密钥或私有主机信息。

---

## 快速开始

### 1. 配置环境变量

```powershell
Copy-Item .env.example .env
# 按需填写 .env 中的 MySQL / Redis / Qdrant 配置；默认 LLM_PROVIDER=mock、TRAVEL_MODE=replay 即可离线运行
```

### 2. 环境自检与本地开发

```powershell
# 启动本地便携 Redis (6379) & Qdrant (6333)（或使用 docker compose up）
.\scripts\start-local-services.ps1

# 校验 MySQL 8.4 / AIOMySQLSaver / Redis / Qdrant / 本地中文向量模型
uv run python scripts/check_env.py

# 代码检查与单元测试
uv run ruff check .
uv run pytest

# 启动后端 (http://127.0.0.1:8000) 与前端 (http://127.0.0.1:5173)
uv run uvicorn backend.app.main:app --reload --port 8000
cd web && npm install && npm run dev
```

更多环境细节见 [docs/ENV_SETUP.md](docs/ENV_SETUP.md)，工程约束与开发规范见 [AGENTS.md](AGENTS.md)。
