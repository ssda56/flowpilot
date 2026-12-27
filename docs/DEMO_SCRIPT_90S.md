# FlowPilot v3.1 — 90 秒产品演示分镜脚本与作品集证据索引

> 适用于面试演示、录屏展示与评审答辩。全程使用离线可控基线（`LLM_PROVIDER=mock` / `TRAVEL_MODE=replay`），或按需切换真实模型密钥（`deepseek`/`qwen`）与高德/OpenWeather 实时模式，顶栏徽章始终诚实标注当前模式，绝不将回放数据标为实时查询。

---

## 1. 启动与演示账号速查

```powershell
# 1. 启动本地便携 Redis & Qdrant 并自检
.\scripts\start-local-services.ps1
uv run python scripts/check_env.py

# 2. 启动后端 API（默认端口 8000）
uv run uvicorn backend.app.main:app --port 8000

# 3. 启动前端工作台（默认端口 5173）
cd web && npm run dev
```

| 账号 ID | 姓名与职位 | 部门 | 角色 | 演示职责 |
|---|---|---|---|---|
| `E01` | 张伟（研发工程师） | 研发部 (`D_RD`) | `employee` | 发起请假改会、差旅规划、多人约会 |
| `E02` | 李娜（销售顾问） | 销售部 (`D_SALES`) | `employee` | 参会人、匿名忙闲隐私验证 |
| `M01` | 陈明（研发主管） | 研发部 (`D_RD`) | `employee`, `manager` | 研发部 L1 审批（年假一级/差旅单级） |
| `M02` | 林岚（销售主管） | 销售部 (`D_SALES`) | `employee`, `manager` | 跨部门权限隔离对照（不可见 E01 申请） |
| `H01` | 周雪（HR 审批人） | 人力资源部 (`D_HR`) | `employee`, `hr` | 全公司年假 L2 终审与阻塞单据维护 |

---

## 2. 90 秒演示

录制前检查当前年份、可用年假和数据模式。请假改会需要 E01 在 2027-05-11 有一场自己组织的会议，普通种子数据未必包含这场会。先准备冲突会议，或使用[自动化测试截图](assets/05-independent-actions.png)。使用两个终端分别启动前后端。

| 时间 | 操作 | 讲解 |
|---|---|---|
| 0–10 秒 | 用 E01 登录，点开模式徽章 | 本次运行使用 Mock 和出行回放，展示的是业务工作流。 |
| 10–30 秒 | 选择“请年假”，核对 5 月 10 至 12 日，发送后只确认年假 | 同一句话产生两张独立的确认卡。请假已提交，原会议仍未改期。 |
| 30–45 秒 | 打开“我的申请”，展示预占余额，切换 M02 和 M01 对比可见申请 | 研发部主管可以处理这笔申请，销售部主管看不到它。服务端按当前会话和部门校验。 |
| 45–65 秒 | 切换 E02，安排会议，在选时界面刷新页面，然后选时 | [任务恢复](assets/06-interrupt-restored.png)后仍需用户选择时段。恢复图只生成建会候选，点击确认才写入会议。 |
| 65–80 秒 | 用 E01 规划上海出差，从执行详情查看 Travel Agent 和 MCP | 出行工具只提供查询。费用计算和时间冲突由后端执行。 |
| 80–90 秒 | 在[评测页面](evaluation.html)筛选“结果不同” | 36 条离线用例中，双 Agent 多通过两条。打开 E1-C06，说明起终点解析和路线工具带来的差异。 |

## 3. 三大实测实验与求职展示证据索引

| 证据类别 | 仓库路径 | 核心量化结论 / 验证亮点 |
|---|---|---|
| **实验一：单/双 Agent 对照评测** | [exp1_agent_mode_report.md](../evals/reports/exp1_agent_mode_report.md)（脚本：[exp1_agent_mode_eval.py](../evals/exp1_agent_mode_eval.py)） | 36 条人工标注用例 × 2 模式 = 72 次运行（离线 `mock+replay` 基线，真实模型待联调）：`delegated` 通过 28 条，`single` 通过 26 条，非差旅任务误派数 = `0`，并附真实失败/降级案例复盘。 |
| **实验二：Travel MCP 协议与故障评测** | [exp2_mcp_report.md](../evals/reports/exp2_mcp_report.md)（脚本：[exp2_mcp_benchmark.py](../evals/exp2_mcp_benchmark.py)） | MCP stdio 热调用 P50 = `1.59 ms`，Redis 缓存命中 P50 = `0.19 ms`；独立 CLI 零 OA DB 复用、断连自动重连（`generation` 递增）与 Schema 漂移拒绝全部实测通过。 |
| **实验三：混合 RAG 30 例四组消融** | [exp3_rag_ablation_report.md](../evals/reports/exp3_rag_ablation_report.md)（脚本：[exp3_rag_ablation.py](../evals/exp3_rag_ablation.py)） | BM25 / Qdrant(512 维) / RRF / RRF+反思补搜 4 组对照：权限可见性与有效期违规率 `0%`，Recall@3 达 `97.53%–100%`。 |
| **T01–T45 完整验收矩阵** | [ACCEPTANCE_MATRIX.md](ACCEPTANCE_MATRIX.md) | 逐条映射 T01–T45 至单元测试、契约测试、并发防死锁/10 并发幂等测试、检查点恢复测试与 Playwright 端到端测试。 |
| **自动化 CI 流水线** | [ci.yml](../.github/workflows/ci.yml) | 无密钥依赖的 Ruff 静态检查、后端离线单元测试与前端 `tsc -b && vite build` 自动门禁。 |
