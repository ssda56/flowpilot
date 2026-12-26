# AGENTS.md — FlowPilot v3.1 开发指南与工程约束

本文件是 `d:\new\flowpilot` 仓库的最高开发规范，所有开发会话与自动化检查必须严格遵守。

---

## 1. 项目边界与核心目标（范围冻结）

- **业务域**：人事年假审批（整天、同自然年、两级审批）、日程协作与忙闲计算（15–180 分钟、15 分钟步长、工作日 09:00–12:00 / 13:00–18:00）、境内单人两地往返差旅辅助与市内行程规划（主管单级审批）。
- **明确不做**：代请、半天假、跨年拆单、周期会议、会议室资源、第三方日历同步、多城联程、实时订票/支付/报销、多租户、通用知识库管理。
- **时间与数值契约**：
  - 统一注入 `Clock`（测试可冻结）；业务日历按 `Asia/Shanghai` 解释。
  - 年假/差旅日期存 `DATE`；交通、会议、确认有效期与事件时间统一转 **UTC** 后存 `DATETIME(6)`，读取时显式按 UTC 解释并转业务时区；API 传带偏移量的 ISO 8601。
  - 事件区间左闭右开 `[start, end)`；费用统一人民币 CNY，服务端用 `Decimal` 与 `DECIMAL(12,2)` 复算，金额非负、预算 > 0。

---

## 2. 基础设施与云 MySQL 8.4 红线

详细环境信息见 `docs/ENV_SETUP.md`。

- **严禁本机安装 MySQL**：全程使用远端云 MySQL 8.4（连接信息仅保存在本地 `.env`，严禁入库）。
- **数据库隔离红线**：
  - 仅允许使用 4 个独立库：`flowpilot`、`flowpilot_checkpoints`、`flowpilot_test`、`flowpilot_test_checkpoints`。
  - **绝对禁止**读取、修改、复用或清理同实例下的其他非 `flowpilot*` 业务数据库。
  - 测试脚手架与清库逻辑必须调用 `tests/conftest.py` 的 `assert_safe_test_db()`，校验库名以 `flowpilot_test` 开头。
- **连接池与事务配置**：
  - 业务库池：`pool_size=5, max_overflow=5, pool_pre_ping=True, pool_recycle=1800`，引擎设置 `isolation_level="READ COMMITTED"`，连接会话级执行 `SET time_zone = '+00:00'`（不影响云实例全局 `+08:00`）。
  - 检查点库池：`minsize=1, maxsize=3, autocommit=True`，会话级 `SET time_zone = '+00:00'`。
- **`AIOMySQLSaver` 已知坑点**：
  - `langgraph-checkpoint-mysql==3.0.0` 的 `parse_conn_string()` **不会**对密码执行 `urllib.parse.unquote()`。
  - 必须使用 `backend/app/config.py` 中的 `settings.get_checkpoint_pool_kwargs()` 解码密码并手动创建 `aiomysql.create_pool(...)` 后传入 `AIOMySQLSaver(conn=pool)`。
- **本地便携服务（无 Docker / 无 WSL）**：
  - Redis `8.12.2`（`127.0.0.1:6379`）与 Qdrant `1.21.0`（`127.0.0.1:6333`）位于 `local_services/`（已 gitignore）。
  - 启动/停止：`.\scripts\start-local-services.ps1` / `.\scripts\stop-local-services.ps1`。
- **本地向量模型**：`BAAI/bge-small-zh-v1.5`（512 维）已离线缓存，支持 `local_files_only=True`。
- **密钥与安全**：严禁提交 `.env` 或在日志、报错、`/api/health` 中回显明文密码、API Key 或敏感连接串。

---

## 3. 架构不可妥协红线

1. **双 Agent 与固定工作流边界**：
   - `Office Agent` 负责意图理解、约束更新、路由选择、必要时差旅委派与结果解释；`Travel Agent` 仅负责地点消歧、天气、市内路线（受有限轮次与预算约束）。
   - LangGraph 路由白名单固定为：`lookup`、`leave`、`meeting`、`leave_with_meetings`、`trip`、`clarify`、`unsupported`；禁止模型动态生成任务图或工具名。
   - 两个 Agent 均**不得**注册提交、审批、撤回或任意 SQL 工具；身份与资源归属永远由服务端会话注入。
   - 纯计算函数（`count_workdays`、`find_common_slots`、`sum_costs`、`check_arrival`）仅由后端确定性代码执行，不交给模型。
   - 单次执行预算：Office ≤ 2 次、Travel ≤ 5 次（合计 ≤ 7 次生成模型请求），MCP ≤ 8 次（每批 ≤ 3 项互不依赖调用），单工具最多重试 1 次，总主动时间 ≤ 60 秒；禁止自动续跑。

2. **两种人工交互严格分离**：
   - **补问 / 消歧 / 选候选时段**：使用 LangGraph `interrupt()` 暂停，通过 `POST /api/runs/{id}/resume`（核对本人、等待状态、`interrupt_id` 与 `expected_revision`，`run_resumes` 按 `(run_id, interrupt_id)` 去重）恢复；**节点内禁止写业务数据**。
   - **业务写入确认（请假/差旅/改会/审批/撤回）**：服务端持久化 `pending_actions` 快照（10 分钟有效，绑定操作者、草案/资源/规则版本），图保存动作 ID 后即结束运行；用户通过 `POST /api/actions/{id}/resolve` 附 `Idempotency-Key` + `X-CSRF-Token` 逐项确认，**此路径不恢复图、不调用模型**。普通表单复用同一快照与命令服务。

3. **并发、锁顺序与数据一致性**：
   - 业务事务内**严禁**任何 LLM、MCP、Redis 或外部网络调用。
   - 所有命令严格按固定顺序加锁：`pending_actions` → `calendar_locks(user_id ASC)` → `leave_balances(employee_id, year)` → `requests(id ASC)` → `meetings(id ASC)` → `reschedule_requests(id ASC)`；集合或版本变化时回滚重试，禁止逆序补锁；死锁最多重试 1 次。
   - `runs` 表必须通过 MySQL 8.4 生成存储列 `active_slot` + `UNIQUE(thread_id, active_slot)` 保证每线程最多一个活跃运行。
   - 所有审批、预览、表单、会议与差旅写入共用 `ConflictService`（`ALLOW` / `WARN` / `BLOCK`，多命中时 `BLOCK` 优先），写入事务内必须重判。

4. **Travel MCP、混合 RAG、Redis 与 Langfuse**：
   - `travel_mcp/` 作为独立 Python 包提供 stdio 入口，暴露且仅暴露 `search_places`、`plan_route`、`get_weather`（必须含 `outputSchema`），由后端和 `tools/travel_cli` 复用；真实模式失败不静默切回 replay。
   - 制度检索默认 `Qdrant + jieba BM25 + RRF (Σ 1/(60+rank))`，取前 5 回查 MySQL `policy_clauses` 校验可见性与有效期，最多保留 3 条证据；证据不足时最多针对缺口补搜 1 次（不引入第三个 Agent）；索引通过 `policy_index_versions` 原子切换，单路不可用时显式标注降级。
   - Redis 仅缓存 `SUCCESS` 外部工具结果，TTL 取上限/有效期/供应方期限最小值；限流超限返回 429，Redis 失联时绕过缓存并退回保守进程内限流。
   - Langfuse 本地默认关闭（`LANGFUSE_ENABLED=false`），开启时仅异步导出脱敏载荷，故障标 `tracing_degraded` 且绝不阻塞业务事务。

---

## 4. 仓库结构

```text
flowpilot/
  AGENTS.md                  # 本文件
  README.md
  compose.yaml               # 容器交付编排（Web/API/MySQL 8.4/Redis/Qdrant）
  pyproject.toml / uv.lock   # Python 3.12 依赖与 ruff/pytest 配置
  backend/
    app/                     # api, agents, workflows, domain, prompts, services, integrations, retrieval, infrastructure, db
    scripts/                 # 索引构建/发布/回滚、演示数据初始化
    migrations/              # Alembic 迁移脚本
    alembic.ini
  travel_mcp/                # 独立 Travel MCP Server 包（stdio + replay/高德/OpenWeather）
  tools/travel_cli/          # 第二个独立 MCP 客户端（不依赖 OA 数据库）
  fixtures/                  # accounts, policies, calendars, travel_replay
  web/                       # React + TypeScript + Vite + Ant Design 工作台
  tests/                     # unit, contract, concurrency, recovery, e2e (T01–T45)
  evals/                     # 实验一（单/双 Agent 36 例）、实验二（MCP）、实验三（RAG 30 例）
  docs/                      # ENV_SETUP.md 及架构/契约/演示文档
  scripts/                   # check_env.py, start-local-services.ps1, stop-local-services.ps1
```

---

## 5. Git 协作、常用命令与推荐推进顺序

- **Git 分支规范**：`main` 分支保持干净且测试全绿；每个里程碑必须从最新 `main` 新建功能分支开发（例如 `git checkout -b feat/m0-db-auth`、`feat/m1-domain-tx` 等），禁止直接在 `main` 上堆积未验收提交。本仓库已配置本地代理（`http://127.0.0.1:7897`），可直接 `git push -u origin <branch>`。

```powershell
# 1. 启动本地 Redis & Qdrant 并自检全链路环境
.\scripts\start-local-services.ps1
uv run python scripts/check_env.py

# 2. 后端代码检查与测试
uv run ruff check .
uv run pytest

# 3. 启动后端 API（开发模式）
uv run uvicorn backend.app.main:app --reload --port 8000

# 4. 前端开发与构建
cd web && npm run dev
cd web && npm run build
```

**推荐里程碑顺序**：
1. **M0**：Alembic 全量表迁移（含 `active_slot` / `CHECK` / `run_resumes` / `policy_index_versions`）+ Seed 模拟数据（E01/E02/M01/M02/H01 + 2027 日历 + 制度）+ Session/Cookie/CSRF/RBAC + 完整 `/api/health`。
2. **M1**：`ConflictService` + 年假/差旅/会议/改期领域状态机 + 纯计算模块 + `pending_actions` 快照与严格锁顺序事务引擎 + 阻塞退出机制。
3. **M2**：`travel_mcp` + `tools/travel_cli` + MCP 网关重连 + Redis 缓存限流 + Qdrant/BM25/RRF 混合 RAG 与反思补搜（同步跑通实验二、实验三）。
4. **M3**：`Model Gateway`（Mock/DeepSeek/Qwen）+ LangChain `@tool` 安全封装 + Office/Travel Agent + LangGraph 固定路由与 `interrupt()` 恢复 + SSE + Langfuse 脱敏导出。
5. **M4**：React + Ant Design 五大工作台区域 + Playwright E2E。
6. **M5**：T01–T45 全量验收回归 + 真实密钥联调 + 实验一（36 用例 Single vs Delegated）报告。
