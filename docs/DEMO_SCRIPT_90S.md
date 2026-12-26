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

## 2. 0–90 秒演示分镜脚本

| 时间段 | 画面与操作 | 讲解要点（核心工程亮点） |
|---|---|---|
| **00–12s** | 打开登录页，点击快捷演示切换 `E01`，进入工作台；悬停/点击顶栏健康徽章与模式徽章 | 强调真实 HttpOnly Cookie + `X-CSRF-Token` 会话鉴权、前端零硬编码凭据、顶栏实时健康探测与 `Replay/Mock/Tracing` 模式透明标注。 |
| **12–34s** | **场景一（请假并处理冲突会议）**：在「办公助手」点击快捷词发送 `2027-05-10 ~ 2027-05-12 请年假并处理冲突会议` → 展示 SSE 实时节点流 → 弹出 2 张独立确认卡（`leave.submit` 与 `meeting.move`）→ 仅确认年假卡 → 切「我的申请」看到预占余额实时更新 | 强调 **Agent 零写库工具** 与 **两种人工交互严格分离**：确认卡走 `/api/actions/{id}/resolve` + `Idempotency-Key` 严格 InnoDB 行锁事务，**不恢复图、不调模型**。 |
| **34–50s** | **权限隔离与逐项审批**：顶栏切换 `M02` 打开「审批与待办」为空 → 切换 `M01` 看到 `E01` 年假单 → 点击「同意」生成审批确认卡并确认 → 状态流转至 `pending_hr` | 强调前端不做权限裁决，所有部门管辖与角色叠加校验均由后端强制执行；审批同样走确认卡与审计落库。 |
| **50–70s** | **场景二（差旅规划与双 Agent 委派）**：切回 `E01`，发送 `规划 2027-06-08 到 2027-06-10 去上海出差` → 展示 `TravelAgent` 市内通勤、天气、`Replay` 徽章、制度依据与 `trip.submit` 确认卡 → 点击「查看执行详情」跳入「执行详情」页 | 展示固定路由白名单、硬预算控制（Office≤2 / Travel≤5 / MCP≤8）、脱敏 `call_traces` 与节点事件流。 |
| **70–90s** | **场景三（日历隐私与多人找空档）**：进入「日历与会议」切换查看 `E02` 展示匿名「忙碌」隐私保护 → 点击「查找共同空档」返回最多 3 个候选时段 → 选用方案 1 建会并通过确认卡落库 | 强调纯计算引擎（`count_workdays` / `find_common_slots` / `sum_costs` / `check_arrival`）100% 确定性后端执行，不交给 LLM 拍脑袋。 |

---

## 3. 三大实测实验与求职展示证据索引

| 证据类别 | 仓库路径 | 核心量化结论 / 验证亮点 |
|---|---|---|
| **实验一：单/双 Agent 对照评测** | [exp1_agent_mode_report.md](file:///d:/new/flowpilot/evals/reports/exp1_agent_mode_report.md)（脚本：[exp1_agent_mode_eval.py](file:///d:/new/flowpilot/evals/exp1_agent_mode_eval.py)） | 36 条人工标注用例 × 2 模式 = 72 次运行（离线 `mock+replay` 基线，真实模型待联调）：`delegated` 在预标外部工具与组合分组工具选择有效率显著优于 `single`，非差旅任务误派数 = `0`，并附真实失败/降级案例复盘。 |
| **实验二：Travel MCP 协议与故障评测** | [exp2_mcp_report.md](file:///d:/new/flowpilot/evals/reports/exp2_mcp_report.md)（脚本：[exp2_mcp_benchmark.py](file:///d:/new/flowpilot/evals/exp2_mcp_benchmark.py)） | MCP stdio 热调用 P50 = `4.03 ms`，Redis 缓存命中 P50 = `0.89 ms`；独立 CLI 零 OA DB 复用、断连自动重连（`generation` 递增）与 Schema 漂移拒绝全部实测通过。 |
| **实验三：混合 RAG 30 例四组消融** | [exp3_rag_ablation_report.md](file:///d:/new/flowpilot/evals/reports/exp3_rag_ablation_report.md)（脚本：[exp3_rag_ablation.py](file:///d:/new/flowpilot/evals/exp3_rag_ablation.py)） | BM25 / Qdrant(512 维) / RRF / RRF+反思补搜 4 组对照：权限可见性与有效期违规率 `0%`，Recall@3 达 `97.53%–100%`。 |
| **T01–T45 完整验收矩阵** | [ACCEPTANCE_MATRIX.md](file:///d:/new/flowpilot/docs/ACCEPTANCE_MATRIX.md) | 逐条映射 T01–T45 至单元测试、契约测试、并发防死锁/10 并发幂等测试、检查点恢复测试与 Playwright 端到端测试。 |
| **自动化 CI 流水线** | [ci.yml](file:///d:/new/flowpilot/.github/workflows/ci.yml) | 无密钥依赖的 Ruff 静态检查、后端离线单元测试与前端 `tsc -b && vite build` 自动门禁。 |
