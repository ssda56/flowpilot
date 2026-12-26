# FlowPilot v3.1 环境配置与交接说明

本文档记录 `d:\new\flowpilot` 已完成的开发环境配置、隔离红线与关键踩坑提示，供后续开发会话直接接入。

## 1. 仓库与目录

- 本地路径：`d:\new\flowpilot`
- GitHub 公开仓库：`https://github.com/ssda56/flowpilot`（已 `git init -b main` 并绑定 `origin`，尚未做首次 commit/push）
- `.gitignore` 已生效并验证忽略：`.env`、`.venv/`、`local_services/`、`node_modules/`、`data/` 等

## 2. 云 MySQL 8.4（严禁本地安装 MySQL）

- 服务器版本：`MySQL 8.4.6`（远端云实例，连接串与凭据仅存本地 `.env`）
- 已创建的 4 个独立库（`utf8mb4` / `utf8mb4_0900_ai_ci`）：
  - `flowpilot`：开发与演示业务库
  - `flowpilot_checkpoints`：LangGraph `AIOMySQLSaver` 检查点库
  - `flowpilot_test`：自动化测试业务库
  - `flowpilot_test_checkpoints`：自动化测试检查点库
- **安全红线**：
  - 严禁读取、修改、复用或清理同实例下的任何非 `flowpilot*` 数据库。
  - 测试清库脚本必须校验库名以 `flowpilot_test` 开头。
  - 连接池控小：业务池 `pool_size=5, max_overflow=5, pool_pre_ping=True, pool_recycle=1800`；检查点池 `minsize=1, maxsize=3`。
  - 会话级设置 `SET time_zone = '+00:00'`（不影响云实例全局 `+08:00`），业务引擎建议 `isolation_level="READ COMMITTED"`。
- **重要踩坑提示（`AIOMySQLSaver`）**：
  - `langgraph-checkpoint-mysql==3.0.0` 的 `AIOMySQLSaver.parse_conn_string()` **不会**对密码执行 `urllib.parse.unquote()`，而 `.env` 中 URL 密码含 `%26`。
  - 业务代码接入检查点库时，请参考 `scripts/check_env.py`：先用 `urllib.parse.unquote(parsed.password)` 解码，再通过 `aiomysql.create_pool(..., minsize=1, maxsize=3, autocommit=True, init_command="SET time_zone = '+00:00'")` 构造连接池并传入 `AIOMySQLSaver(conn=pool)`。

## 3. 本地便携版 Redis 与 Qdrant（无 Docker / 无 WSL）

- 目录：`d:\new\flowpilot\local_services\`（已 gitignore）
  - Redis：`8.12.2`（`127.0.0.1:6379`）
  - Qdrant：`1.21.0`（HTTP `127.0.0.1:6333`，gRPC `127.0.0.1:6334`）
- 启停脚本：
  - 启动：`pwsh -File d:\new\flowpilot\scripts\start-local-services.ps1`
  - 停止：`pwsh -File d:\new\flowpilot\scripts\stop-local-services.ps1`

## 4. Python 3.12 (`uv`) 与本地中文向量模型

- 工具链：`Python 3.12.14`（`.venv`）、`uv 0.12.18`、`Node v24.21.0`、`npm 11.19.0`
- 已锁定核心依赖（详见 `pyproject.toml` 与 `uv.lock`）：
  - `fastapi==0.168.5`、`pydantic==2.14.4`、`sqlalchemy==2.1.10`、`aiomysql==0.3.2`、`alembic==1.20.1`
  - `langchain==1.7.1`、`langgraph==1.3.6`、`langgraph-checkpoint-mysql==3.0.0`、`mcp==2.4.1`、`langfuse==5.3.0`
  - `redis==8.2.1`、`qdrant-client==1.21.0`、`rank-bm25==0.2.2`、`jieba==0.42.1`、`sentence-transformers==6.3.0`
- 本地向量模型：`BAAI/bge-small-zh-v1.5` 已离线缓存（输出维度 `512`），可 `local_files_only=True` 加载。
- 默认开发模式：`.env` 中 `LLM_PROVIDER=mock`、`TRAVEL_MODE=replay`、`LANGFUSE_ENABLED=false`。

## 5. 一键环境自检

新会话开始前可运行：

```powershell
cd d:\new\flowpilot
.\scripts\start-local-services.ps1
uv run python scripts/check_env.py
```

5 项全部 `[PASS]` 即可直接开始 M0/M1 开发。
